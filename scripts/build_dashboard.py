#!/usr/bin/env python3
"""Generate kibana/kea-dhcp-dashboard.ndjson (data view, saved search, Lens panels, dashboard).

Usage: scripts/build_dashboard.py [--check]

The NDJSON is a Kibana saved-objects export, importable from Stack Management >
Saved Objects or with scripts/install.sh. Edit this file rather than the NDJSON.
--check exits non-zero when the committed NDJSON is out of date (used in CI).
"""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "kibana/kea-dhcp-dashboard.ndjson"

DATA_VIEW_ID = "logs-kea.dhcp"
DASHBOARD_ID = "kea-dhcp-overview"
SEARCH_ID = "kea-dhcp-errors-warnings"
CLIENT_SEARCH_ID = "kea-dhcp-clients"
LAYER = "layer1"

# Oldest migration versions whose document shape matches what this script
# writes. Kibana runs any newer migrations on import, so one export works on
# every release from 8.9 on, including 9.x.
MIGRATION_VERSIONS = {"index-pattern": "8.0.0", "search": "8.0.0", "lens": "8.9.0", "dashboard": "8.9.0"}

LEASE_ACTIONS = 'event.action : ("lease-allocated" or "lease-reused" or "lease-released" or "lease-declined" or "lease-offered" or "allocation-failed")'
# kea_expected_warning: warnings Kea logs at every start and reload with
# multi-threading on, which need no action (see the pipeline).
PROBLEM_LEVELS = 'log.level : ("error" or "fatal" or "warn") and not tags : "kea_expected_warning"'
HA_PROBLEMS = ('event.action : ("ha-communication-interrupted" or "ha-heartbeat-failed" or "ha-lease-update-failed"'
               ' or "ha-sync-failed" or "ha-terminated" or "ha-invalid-partner-state")')
API_FAILURES = 'event.action : ("api-auth-failed" or "tls-handshake-failed" or "api-command-rejected")'
CONFIG_ACTIONS = 'event.action : ("config-applied" or "config-reload-requested" or "config-failed")'


def kql(query):
    return {"query": query, "language": "kuery"}


# Lens column builders.

def count(label, query=None):
    col = {
        "label": label,
        "customLabel": True,
        "dataType": "number",
        "operationType": "count",
        "isBucketed": False,
        "scale": "ratio",
        "sourceField": "___records___",
        "params": {"emptyAsNull": False},
    }
    if query:
        col["filter"] = kql(query)
    return col


def unique_count(label, field, query=None):
    col = {
        "label": label,
        "customLabel": True,
        "dataType": "number",
        "operationType": "unique_count",
        "isBucketed": False,
        "scale": "ratio",
        "sourceField": field,
        "params": {"emptyAsNull": False},
    }
    if query:
        col["filter"] = kql(query)
    return col


def last_value(label, field):
    """The field's value in the most recent document that has it."""
    return {
        "label": label,
        "customLabel": True,
        "dataType": "string",
        "operationType": "last_value",
        "isBucketed": False,
        "scale": "ordinal",
        "sourceField": field,
        "filter": kql(f"{field} : *"),
        "params": {"sortField": "@timestamp", "showArrayValues": False},
    }


def last_seen(label="Last seen"):
    return {
        "label": label,
        "customLabel": True,
        "dataType": "date",
        "operationType": "max",
        "isBucketed": False,
        "scale": "ratio",
        "sourceField": "@timestamp",
        "params": {},
    }


def date_histogram():
    return {
        "label": "@timestamp",
        "dataType": "date",
        "operationType": "date_histogram",
        "isBucketed": True,
        "scale": "interval",
        "sourceField": "@timestamp",
        "params": {"interval": "auto", "includeEmptyRows": True, "dropPartials": False},
    }


def terms(label, field, order_by, size=10, data_type="string", other=True):
    return {
        "label": label,
        "customLabel": True,
        "dataType": data_type,
        "operationType": "terms",
        "isBucketed": True,
        "scale": "ordinal",
        "sourceField": field,
        "params": {
            "size": size,
            "orderBy": {"type": "column", "columnId": order_by},
            "orderDirection": "desc",
            "otherBucket": other,
            "missingBucket": False,
            "parentFormat": {"id": "terms"},
            "include": [],
            "exclude": [],
            "includeIsRegex": False,
            "excludeIsRegex": False,
        },
    }


# Lens visualization builders. Each returns (visualizationType, columns, visualization).

def metric(column):
    vis = {"layerId": LAYER, "layerType": "data", "metricAccessor": "m"}
    return "lnsMetric", {"m": column}, vis


def xy(series_type, metric_col, split_col=None, legend="right"):
    columns = {"x": date_histogram()}
    layer = {
        "layerId": LAYER,
        "layerType": "data",
        "seriesType": series_type,
        "xAccessor": "x",
        "accessors": ["y"],
        "position": "top",
        "showGridlines": False,
    }
    if split_col:
        columns["s"] = split_col
        layer["splitAccessor"] = "s"
    columns["y"] = metric_col
    vis = {
        "legend": {"isVisible": True, "position": legend},
        "valueLabels": "hide",
        "fittingFunction": "Zero",
        "preferredSeriesType": series_type,
        "layers": [layer],
        "axisTitlesVisibilitySettings": {"x": False, "yLeft": False, "yRight": True},
    }
    return "lnsXY", columns, vis


def donut(group_col, metric_col):
    vis = {
        "shape": "donut",
        "layers": [{
            "layerId": LAYER,
            "layerType": "data",
            "primaryGroups": ["g"],
            "metrics": ["m"],
            "numberDisplay": "percent",
            "categoryDisplay": "default",
            "legendDisplay": "default",
            "nestedLegend": False,
        }],
    }
    return "lnsPie", {"g": group_col, "m": metric_col}, vis


def table(columns):
    vis = {
        "layerId": LAYER,
        "layerType": "data",
        "columns": [{"columnId": cid, "isTransposed": False} for cid in columns],
    }
    return "lnsDatatable", columns, vis


def lens(obj_id, title, description, spec, query=""):
    vis_type, columns, vis = spec
    return {
        "type": "lens",
        "id": obj_id,
        "attributes": {
            "title": title,
            "description": description,
            "visualizationType": vis_type,
            "state": {
                "datasourceStates": {
                    "formBased": {
                        "layers": {
                            LAYER: {
                                "columns": columns,
                                "columnOrder": list(columns),
                                "incompleteColumns": {},
                                "sampling": 1,
                            }
                        }
                    }
                },
                "visualization": vis,
                "query": kql(query),
                "filters": [],
                "internalReferences": [],
                "adHocDataViews": {},
            },
        },
        "references": [{
            "type": "index-pattern",
            "id": DATA_VIEW_ID,
            "name": f"indexpattern-datasource-layer-{LAYER}",
        }],
    }


# (id, title, description, spec, query, grid x, y, w, h)
PANELS = [
    ("kea-dhcp-kpi-leases", "Leases allocated",
     "DHCP4_LEASE_ALLOC / DHCP6_LEASE_ALLOC / DHCP6_PD_LEASE_ALLOC events, including renewals.",
     metric(count("Leases allocated", 'event.action : "lease-allocated"')), "", 0, 0, 8, 6),
    ("kea-dhcp-kpi-leases-v4", "IPv4 leases",
     "DHCP4 lease allocations (network.type ipv4).",
     metric(count("IPv4 leases", 'event.action : "lease-allocated" and network.type : "ipv4"')), "", 8, 0, 5, 6),
    ("kea-dhcp-kpi-leases-v6", "IPv6 leases",
     "DHCP6 lease allocations, including prefix delegations (network.type ipv6).",
     metric(count("IPv6 leases", 'event.action : "lease-allocated" and network.type : "ipv6"')), "", 13, 0, 5, 6),
    ("kea-dhcp-kpi-leases-reused", "Leases reused",
     "DHCP4_LEASE_REUSE / DHCP6_LEASE_REUSE / DHCP6_PD_LEASE_REUSE events: a client renewing the "
     "lease it already holds.",
     metric(count("Leases reused", 'event.action : "lease-reused"')), "", 18, 0, 5, 6),
    ("kea-dhcp-kpi-clients", "Active clients",
     "Distinct clients — by MAC, or DHCPv6 DUID — that were allocated or reused a lease.",
     metric(unique_count("Active clients", "client.identifier", 'event.action : ("lease-allocated" or "lease-reused")')), "", 23, 0, 5, 6),
    ("kea-dhcp-kpi-releases", "Leases released",
     "Clients that released their lease (DHCPRELEASE / RELEASE).",
     metric(count("Leases released", 'event.action : "lease-released"')), "", 28, 0, 5, 6),
    ("kea-dhcp-kpi-declines", "Leases declined",
     "Addresses found already in use: a client's DHCPDECLINE / DECLINE, or Kea's ping check "
     "(DHCP4_SERVER_INITIATED_DECLINE). Usually an address conflict.",
     metric(count("Leases declined", 'event.action : "lease-declined"')), "", 33, 0, 5, 6),
    ("kea-dhcp-kpi-alloc-fail", "Allocation failures",
     "ALLOC_ENGINE_*_ALLOC_FAIL*: Kea had no address to give. Often a full pool or an unmatched client class.",
     metric(count("Allocation failures", 'event.action : "allocation-failed"')), "", 38, 0, 5, 6),
    ("kea-dhcp-kpi-problems", "Errors and warnings",
     "Log entries at WARN, ERROR or FATAL severity, without the multi-threading notices Kea logs at every "
     "start and reload (tag kea_expected_warning).",
     metric(count("Errors and warnings", PROBLEM_LEVELS)), "", 43, 0, 5, 6),

    ("kea-dhcp-lease-activity", "Lease activity over time",
     "Lease lifecycle events by action.",
     xy("bar_stacked", count("Events"), terms("Action", "event.action", "y", size=10)),
     LEASE_ACTIONS, 0, 6, 32, 12),
    ("kea-dhcp-severity", "Log severity",
     "Share of log entries by Kea severity.",
     donut(terms("Severity", "log.level", "m", size=5, other=False), count("Events")),
     "", 32, 6, 16, 12),

    ("kea-dhcp-alloc-fail-time", "Allocation failures over time",
     "Allocation failures by Kea service (kea-dhcp4 / kea-dhcp6).",
     xy("bar_stacked", count("Allocation failures"), terms("Service", "service.name", "y", size=5)),
     'event.action : "allocation-failed"', 0, 18, 24, 12),
    ("kea-dhcp-volume-by-server", "Log volume by server",
     "Events per DHCP server. In an HA pair both servers should track each other.",
     xy("line", count("Events"), terms("Server", "host.name", "y", size=10)),
     "", 24, 18, 24, 12),

    ("kea-dhcp-top-clients", "Top clients",
     "Clients with the most lease allocations and renewals. A client is identified by its MAC, or by "
     "its DHCPv6 DUID when Kea has no hardware address for it. The IP column is the address most "
     "recently tied to the client, from its lease events or a logged reservation; Addresses counts "
     "the distinct ones in the time range. Hostnames are not shown here: they only exist for "
     "reservation-add events. To dig into one client, search the Kea DHCP clients log table "
     "by MAC, DUID or IP.",
     table({
         "c": terms("Client", "client.identifier", "n", size=20, other=False),
         "i": last_value("IP", "client.ip"),
         "n": count("Leases", 'event.action : ("lease-allocated" or "lease-reused")'),
         "a": unique_count("Addresses", "client.ip"),
         "t": last_seen(),
     }),
     'event.action : ("lease-allocated" or "lease-reused" or "lease-released" or "reservation-added")',
     0, 30, 24, 14),
    ("kea-dhcp-top-codes", "Top Kea message IDs",
     "Most frequent Kea log message IDs, without HA heartbeats (one COMMAND_RECEIVED per server every "
     "heartbeat-delay). See the Kea messages manual for each ID.",
     table({
         "c": terms("Message ID", "event.code", "n", size=20, other=False),
         "n": count("Events"),
         "t": last_seen(),
     }),
     'not kea.command : "ha-heartbeat"', 24, 30, 24, 14),

    ("kea-dhcp-alloc-fail-clients", "Clients failing allocation",
     "Clients Kea could not give an address to.",
     table({
         "c": terms("Client", "client.identifier", "n", size=20, other=False),
         "n": count("Failures"),
         "t": last_seen(),
     }),
     'event.action : "allocation-failed"', 0, 44, 24, 12),
    ("kea-dhcp-declined-addresses", "Declined addresses",
     "Addresses another device already uses, reported by a client's DHCPDECLINE or found by Kea's ping check. "
     "Kea holds each one for decline-probation-period.",
     table({
         "c": terms("Address", "kea.lease.address", "n", size=20, data_type="ip", other=False),
         "n": count("Declines"),
         "r": last_value("Last found by", "event.reason"),
         "t": last_seen(),
     }),
     'event.action : "lease-declined"', 24, 44, 24, 12),

    ("kea-dhcp-ha-state", "HA state by server",
     "Latest high-availability state each server reported (HA_STATE_TRANSITION, HA_LOCAL_DHCP_*). "
     "PARTNER-DOWN, WAITING or TERMINATED needs a look.",
     table({
         "s": terms("HA server", "kea.ha.server_name", "t", size=20, other=False),
         "st": last_value("State", "kea.ha.state"),
         "ps": last_value("Partner state", "kea.ha.partner_state"),
         "t": last_seen("Last change"),
     }),
     "kea.ha.state : *", 0, 56, 24, 12),
    ("kea-dhcp-ha-problems", "HA problems over time",
     "Failed heartbeats, lease updates and syncs, interrupted communication with the partner, and terminated HA service.",
     xy("bar_stacked", count("Events"), terms("Problem", "event.action", "y", size=10)),
     HA_PROBLEMS, 24, 56, 24, 12),

    ("kea-dhcp-api-failures", "API access failures",
     "Control API requests refused: wrong or missing credentials, or a TLS client without a valid "
     "certificate. Kea logs these at INFO, so they are not in the warnings count.",
     xy("bar_stacked", count("Failures"), terms("Failure", "event.action", "y", size=5)),
     API_FAILURES, 0, 68, 16, 12),
    ("kea-dhcp-api-commands", "API commands",
     "Commands received over the control API or socket, without HA heartbeats.",
     table({
         "c": terms("Command", "kea.command", "n", size=20, other=False),
         "n": count("Count"),
         "t": last_seen(),
     }),
     'event.action : "command-received" and not kea.command : "ha-heartbeat"', 16, 68, 16, 12),
    ("kea-dhcp-config-changes", "Configuration loads and reloads",
     "Configurations applied, reloads requested (systemctl reload, config-reload) and failed loads. "
     "A failed reload leaves the previous configuration running.",
     xy("bar_stacked", count("Events"), terms("Action", "event.action", "y", size=5)),
     CONFIG_ACTIONS, 32, 68, 16, 12),
]


def data_view():
    return {
        "type": "index-pattern",
        "id": DATA_VIEW_ID,
        "attributes": {
            "title": "logs-kea.dhcp-*",
            "name": "Kea DHCP logs",
            "timeFieldName": "@timestamp",
        },
        "references": [],
    }


def saved_search():
    source = {
        "query": kql(PROBLEM_LEVELS),
        "filter": [],
        "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index",
    }
    return {
        "type": "search",
        "id": SEARCH_ID,
        "attributes": {
            "title": "Kea DHCP errors and warnings",
            "description": "Kea log entries at WARN, ERROR or FATAL severity.",
            "columns": ["host.name", "log.level", "log.logger", "event.code", "message"],
            "sort": [["@timestamp", "desc"]],
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps(source)},
        },
        "references": [{
            "name": "kibanaSavedObjectMeta.searchSourceJSON.index",
            "type": "index-pattern",
            "id": DATA_VIEW_ID,
        }],
    }


def clients_saved_search():
    source = {
        "query": kql('event.action : ("lease-allocated" or "lease-reused" or "lease-released"'
                     ' or "lease-offered" or "lease-declined" or "reservation-added")'),
        "filter": [],
        "indexRefName": "kibanaSavedObjectMeta.searchSourceJSON.index",
    }
    return {
        "type": "search",
        "id": CLIENT_SEARCH_ID,
        "attributes": {
            "title": "Kea DHCP clients",
            "description": "Lease and reservation events per client. Events where Kea identified the "
                           "client carry client.ids — its MAC in both notations, its DUID and its "
                           "address in one field — so client.ids : \"192.0.2.10\" or "
                           "client.ids : \"08:00:2b:02:3f:4e\" finds it by any of them. Per field: "
                           "client.identifier (MAC or DUID), kea.client.hwaddr, kea.client.duid, "
                           'client.ip, or a logged hostname (client.hostname : "host21").',
            "columns": ["host.name", "event.action", "client.identifier", "client.hostname", "client.ip", "message"],
            "sort": [["@timestamp", "desc"]],
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps(source)},
        },
        "references": [{
            "name": "kibanaSavedObjectMeta.searchSourceJSON.index",
            "type": "index-pattern",
            "id": DATA_VIEW_ID,
        }],
    }


def dashboard():
    panels, refs = [], []
    layout = [(p[0], "lens", p[5], p[6], p[7], p[8]) for p in PANELS]
    layout.append((SEARCH_ID, "search", 0, 80, 48, 15))
    layout.append((CLIENT_SEARCH_ID, "search", 0, 95, 48, 12))
    for i, (obj_id, obj_type, x, y, w, h) in enumerate(layout, 1):
        idx = f"p{i}"
        panels.append({
            "type": obj_type,
            "panelIndex": idx,
            "gridData": {"x": x, "y": y, "w": w, "h": h, "i": idx},
            # Metric tiles already show their title inside the tile.
            "embeddableConfig": {"enhancements": {}, **({"hidePanelTitles": True} if obj_id.startswith("kea-dhcp-kpi-") else {})},
            "panelRefName": f"panel_{idx}",
        })
        refs.append({"name": f"{idx}:panel_{idx}", "type": obj_type, "id": obj_id})

    # One options-list control pinned above the panels, over client.ids: the
    # field the pipeline fills with every identifier a client event carries —
    # the MAC in both notations, the DUID, and the address. Typing an IP, part
    # of a MAC in either notation or part of a DUID narrows the one option
    # list (searchTechnique wildcard); picking a value pins a dashboard filter,
    # so every panel and both saved searches follow, and the clients table
    # shows the rest of the client's identity in the row — the MAC or DUID
    # beside the picked IP, the IP beside the picked MAC or DUID.
    #
    # One control over one field rather than one dropdown per field because a
    # keystroke never cascades between two controls — only a picked value
    # does — and an options-list control reads a single field, so the
    # identifiers have to share one field for a single search box to match
    # IPs, MACs and DUIDs alike.
    #
    # Two things keep the control working across Kibana versions:
    # - explicitInput.dataViewId binds it to the data view directly, the way
    #   the postfix repository's working Host control does.
    # - it carries its data-view reference under both naming schemes seen in
    #   the wild: "<control-id>:optionsListDataView", which the 8.15 and 9.1
    #   control-group code matches, and "controlGroup_<control-id>:optionsListDataView",
    #   which the postfix dashboards carry and which work on 8.19. Each
    #   version's prefix filter picks up only its own; the other resolves
    #   harmlessly. A control left with neither a matching reference nor the
    #   dataViewId has no data view and 500s when clicked.
    controls = [
        ("kea-dhcp-control-ids", "client.ids", "Client (IP, MAC or DUID)"),
    ]
    control_panels = {}
    for order, (cid, field, title) in enumerate(controls):
        control_panels[cid] = {
            "type": "optionsListControl",
            "order": order,
            "grow": True,
            "width": "medium",
            "explicitInput": {
                "id": cid,
                "dataViewId": DATA_VIEW_ID,
                "fieldName": field,
                "title": title,
                "searchTechnique": "wildcard",
                "selectedOptions": [],
                "enhancements": {},
            },
        }
        for ref_prefix in ("", "controlGroup_"):
            refs.append({
                "name": f"{ref_prefix}{cid}:optionsListDataView",
                "type": "index-pattern",
                "id": DATA_VIEW_ID,
            })

    return {
        "type": "dashboard",
        "id": DASHBOARD_ID,
        "attributes": {
            "title": "[Kea DHCP] Overview",
            "description": "Lease activity by address family, allocation failures, address conflicts, HA, API access and configuration changes from ISC Kea DHCP logs.",
            "panelsJSON": json.dumps(panels),
            "optionsJSON": json.dumps({"useMargins": True, "syncColors": False, "syncCursor": True, "syncTooltips": False, "hidePanelTitles": False}),
            "controlGroupInput": {
                "chainingSystem": "HIERARCHICAL",
                "controlStyle": "oneLine",
                "ignoreParentSettingsJSON": json.dumps({
                    "ignoreFilters": False,
                    "ignoreQuery": False,
                    "ignoreTimerange": False,
                    "ignoreValidations": False,
                }),
                "panelsJSON": json.dumps(control_panels),
            },
            "timeRestore": True,
            "timeFrom": "now-24h",
            "timeTo": "now",
            "refreshInterval": {"pause": False, "value": 60000},
            "kibanaSavedObjectMeta": {"searchSourceJSON": json.dumps({"query": kql(""), "filter": []})},
        },
        "references": refs,
    }


def main():
    objects = [data_view(), saved_search(), clients_saved_search()]
    objects += [lens(p[0], p[1], p[2], p[3], p[4]) for p in PANELS]
    objects.append(dashboard())
    for o in objects:
        o["coreMigrationVersion"] = "8.8.0"
        o["typeMigrationVersion"] = MIGRATION_VERSIONS[o["type"]]
    rendered = "".join(json.dumps(o, sort_keys=True) + "\n" for o in objects)
    if "--check" in sys.argv:
        if not OUT.exists() or OUT.read_text() != rendered:
            sys.exit(f"{OUT.relative_to(ROOT)} is stale; run scripts/build_dashboard.py")
        return
    OUT.write_text(rendered)
    print(f"wrote {OUT.relative_to(ROOT)} ({len(objects)} objects)")


if __name__ == "__main__":
    main()
