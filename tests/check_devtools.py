#!/usr/bin/env python3
"""Run the Dev Tools console file against Elasticsearch, then index the samples
the way Fleet's Custom Logs integration does.

Usage: ES_URL=http://localhost:9200 tests/check_devtools.py

Fleet does not create an index template for the dataset name a custom logs
integration uses (checked on 8.19.26), so install-fleet.txt installs this
repo's logs-kea.dhcp index template: it composes the logs-kea.dhcp@custom
mappings and sets index.default_pipeline. The check replays the console
file, then indexes the samples into a scratch data stream the installed
template matches, with a Fleet-style stand-in template on top, and verifies
every sample parses and kea.lease.address maps as ip. Finally it replays
the mapping-update request against a stream whose backing index already
maps event.dataset as a valued constant_keyword — the state Fleet's
dataset templates leave behind — which the request must tolerate. It
replays the request once more against a stream with Fleet's
index.mapping.ignore_malformed setting, where a body mapping @timestamp
is rejected; the request must leave the field out.
"""
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from test_pipeline import ESError, es, events  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONSOLE = ROOT / "elasticsearch/dev_tools/install-fleet.txt"
STREAM = "logs-kea.dhcp-fleettest"
CONFLICT_STREAM = "logs-kea.dhcp-conflicttest"
CONFLICT_TEMPLATE = "logs-kea.dhcp-conflicttest"
TIMESTAMP_STREAM = "logs-kea.dhcp-ignoremalformedtest"
REQUEST = re.compile(r"^(GET|PUT|POST|DELETE) (\S+)$")


def requests(text):
    """Split a Kibana console file into (method, path, body) tuples."""
    out = []
    for line in text.splitlines():
        if line.startswith("#"):
            continue
        m = REQUEST.match(line)
        if m:
            out.append([m.group(1), "/" + m.group(2).lstrip("/"), ""])
        elif out:
            out[-1][2] += line + "\n"
    return [(m, p, json.loads(b) if b.strip() else None) for m, p, b in out]


def main():
    reqs = requests(CONSOLE.read_text())
    for method, path, body in reqs:
        result = es(method, path, body)
        if path.endswith("/_simulate"):
            src = result["docs"][0]["doc"]["_source"]
            if src["event"].get("action") != "lease-allocated" or src["client"]["ip"] != "192.0.2.10":
                sys.exit(f"FAIL simulate in console file returned {json.dumps(src)}")
        print(f"ok   {method} {path}")

    # Fleet-style stand-in template, on top of the repo's own index template
    # the console file installed (its logs-kea.dhcp-* pattern matches this
    # stream too). Higher priority, so its composition is applied first.
    es("PUT", f"/_index_template/{STREAM}", {
        "index_patterns": [STREAM],
        "data_stream": {},
        "priority": 500,
        "composed_of": ["logs@mappings", "logs@settings", "logs-kea.dhcp@custom", "ecs@mappings"],
        "ignore_missing_component_templates": ["ecs@mappings"],
    })
    messages = [m for s in sorted((ROOT / "samples").glob("*.log")) for m in events(s)]
    bulk = "".join(
        json.dumps({"create": {}}) + "\n"
        + json.dumps({"@timestamp": "2026-01-01T00:00:00Z", "message": m,
                      "data_stream": {"type": "logs", "dataset": "kea.dhcp", "namespace": "fleettest"}}) + "\n"
        for m in messages
    )
    try:
        result = es("POST", f"/{STREAM}/_bulk?refresh=true&pipeline=logs-kea.dhcp", bulk, ndjson=True)
        failed = [i["create"]["error"] for i in result["items"] if "error" in i["create"]]
        es("GET", f"/_cluster/health/{STREAM}?wait_for_status=yellow&timeout=30s")
        failures = es("POST", f"/{STREAM}/_count", {"query": {"term": {"tags": "kea_parse_failure"}}})["count"]
        mapping = es("GET", f"/{STREAM}/_mapping/field/kea.lease.address")
        types = {f["mappings"]["kea.lease.address"]["mapping"]["address"]["type"] for f in mapping.values()}
    finally:
        es("DELETE", f"/_data_stream/{STREAM}")
        es("DELETE", f"/_index_template/{STREAM}")
    if failed or failures or types != {"ip"}:
        sys.exit(f"FAIL Fleet-style indexing: {len(failed)} rejected, {failures} parse failures, "
                 f"kea.lease.address mapped as {types}; first error: {failed[:1]}")
    print(f"ok   indexed {len(messages)} events Fleet-style into {STREAM}")

    conflict_check(reqs)
    timestamp_check(reqs)


def field_param(stream, field, param):
    """One mapping parameter of a field, as the set of values across backing indices."""
    result = es("GET", f"/{stream}/_mapping/field/{field}")
    leaf = field.rsplit(".", 1)[-1]
    return {m["mappings"][field]["mapping"][leaf].get(param) for m in result.values()}


def conflict_check(reqs):
    """Replay the mapping-update request against a valued constant_keyword.

    Fleet's dataset templates map event.dataset as a constant_keyword with
    the dataset value; this repo's template maps it without one. A stream
    can therefore carry either form, and Elasticsearch cannot change a
    constant_keyword's value on an existing index. The update body must
    leave constant_keyword fields out: re-sending event.dataset without the
    value 400s the whole request ("Cannot update parameter [value] from
    [kea.dhcp] to [null]"), so no field a release adds applies at all.
    """
    es("PUT", "/_index_template/" + CONFLICT_TEMPLATE, {
        "index_patterns": [CONFLICT_STREAM],
        "data_stream": {},
        "priority": 500,
        "template": {"mappings": {"properties": {
            "@timestamp": {"type": "date"},
            "event": {"properties": {
                "dataset": {"type": "constant_keyword", "value": "kea.dhcp"},
            }},
        }}},
    })
    try:
        es("POST", "/_data_stream/" + CONFLICT_STREAM)
        values = field_param(CONFLICT_STREAM, "event.dataset", "value")
        if values != {"kea.dhcp"}:
            sys.exit(f"FAIL conflict setup: event.dataset value is {values}, wanted {{'kea.dhcp'}}")

        # The body an older install-fleet.txt sent: event.dataset without
        # the value. It must still be rejected — that 400 is the bug.
        legacy = {"properties": {"event": {"properties": {
            "dataset": {"type": "constant_keyword"}}}}}
        try:
            es("PUT", f"/{CONFLICT_STREAM}/_mapping", legacy)
        except ESError as e:
            if "conflicts with existing mapper" not in str(e):
                raise
            print("ok   legacy constant_keyword body still rejected")
        else:
            sys.exit(f"FAIL legacy body was accepted on {CONFLICT_STREAM}; "
                     "the regression no longer reproduces")

        # The real request 4 from the console file must now apply.
        method, path, body = next(r for r in reqs if r[0] == "PUT" and "/_mapping" in r[1])
        es(method, path, body)
        types = field_param(CONFLICT_STREAM, "client.identifier", "type")
        if types != {"keyword"}:
            sys.exit(f"FAIL request 4 left client.identifier mapped as {types}")
        values = field_param(CONFLICT_STREAM, "event.dataset", "value")
        if values != {"kea.dhcp"}:
            sys.exit(f"FAIL request 4 changed event.dataset value to {values}")
        print(f"ok   request 4 applied to {CONFLICT_STREAM} with a valued constant_keyword in place")
    finally:
        for path in (f"/_data_stream/{CONFLICT_STREAM}", "/_index_template/" + CONFLICT_TEMPLATE):
            try:
                es("DELETE", path)
            except ESError:
                pass


def timestamp_check(reqs):
    """Replay the mapping-update request against a Fleet-style stream.

    Fleet maps logs data streams with index.mapping.ignore_malformed set to
    true, and a data stream's timestamp field cannot have ignore_malformed:
    a body that maps @timestamp without an explicit ignore_malformed false
    has the field parsed with the setting's true default, and the data
    stream timestamp validation rejects the whole request ("data stream
    timestamp field [@timestamp] has disallowed [ignore_malformed]
    attribute specified"), so no field in it applies at all. The request 4
    body must leave @timestamp out; every backing index already maps it.
    """
    es("PUT", "/_index_template/" + TIMESTAMP_STREAM, {
        "index_patterns": [TIMESTAMP_STREAM],
        "data_stream": {},
        "priority": 500,
        "template": {
            "settings": {"index.mapping.ignore_malformed": True},
            "mappings": {"properties": {"@timestamp": {"type": "date"}}},
        },
    })
    try:
        es("POST", "/_data_stream/" + TIMESTAMP_STREAM)

        # The body an older install-fleet.txt sent: @timestamp mapped bare,
        # with a new field alongside. It must still be rejected — that 400 is
        # the bug, and the rejection drops the new field with it.
        legacy = {"properties": {
            "@timestamp": {"type": "date"},
            "client": {"properties": {"ids": {"type": "keyword"}}},
        }}
        try:
            es("PUT", f"/{TIMESTAMP_STREAM}/_mapping", legacy)
        except ESError as e:
            if "disallowed [ignore_malformed]" not in str(e):
                raise
            print("ok   legacy body with bare @timestamp still rejected")
        else:
            sys.exit(f"FAIL legacy body was accepted on {TIMESTAMP_STREAM}; "
                     "the regression no longer reproduces")

        # The real request 4 from the console file must now apply.
        method, path, body = next(r for r in reqs if r[0] == "PUT" and "/_mapping" in r[1])
        es(method, path, body)
        types = field_param(TIMESTAMP_STREAM, "client.ids", "type")
        if types != {"keyword"}:
            sys.exit(f"FAIL request 4 left client.ids mapped as {types}")
        print(f"ok   request 4 applied to {TIMESTAMP_STREAM} with index.mapping.ignore_malformed true")
    finally:
        for path in (f"/_data_stream/{TIMESTAMP_STREAM}", f"/_index_template/{TIMESTAMP_STREAM}"):
            try:
                es("DELETE", path)
            except ESError:
                pass


if __name__ == "__main__":
    try:
        main()
    except ESError as e:
        sys.exit(str(e))
