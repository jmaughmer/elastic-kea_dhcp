# Manual install: Kibana Dev Tools and Fleet Custom Logs

This guide installs everything from the Kibana UI, with no scripts. Elastic Agent collects the logs through Fleet's **Custom Logs** integration.

You will:

1. Create the ingest pipeline, field mappings and index template in **Dev Tools**.
2. Add the **Custom Logs** integration to the agent policy of your Kea servers.
3. Import the dashboard in **Saved Objects**.

Requirements: Elasticsearch and Kibana 8.12 or newer, Fleet set up, and Elastic Agent enrolled on each Kea server. Kea must use its default log layout, file output in `/var/log/kea/` (see [Log format](../README.md#log-format)).

## 1. Pipeline, mappings and index template (Dev Tools)

1. Open [`elasticsearch/dev_tools/install-fleet.txt`](../elasticsearch/dev_tools/install-fleet.txt) and copy the whole file.
2. In Kibana, go to **Management > Dev Tools > Console**.
3. Clear the editor, paste, select everything (Ctrl+A, or Cmd+A on macOS) and press **Ctrl+Enter** (Cmd+Enter) to send all requests.

The file sends four requests:

| Request | What it does | Expected response |
| --- | --- | --- |
| `PUT _ingest/pipeline/logs-kea.dhcp` | Creates the pipeline that parses Kea log lines | `"acknowledged": true` |
| `PUT _component_template/logs-kea.dhcp@custom` | Creates the field mappings | `"acknowledged": true` |
| `PUT _index_template/logs-kea.dhcp` | Composes the mappings into the `logs-kea.dhcp-*` data stream and sets it to run the pipeline by default | `"acknowledged": true` |
| `POST _ingest/pipeline/logs-kea.dhcp/_simulate` | Parses one sample line as a check | A document with `"action": "lease-allocated"` and `"ip": "192.0.2.10"` |

Fleet does not create an index template for the dataset name a custom logs integration uses, and it does not pick up the `logs-kea.dhcp@custom` component template on its own (checked on 8.19.26: the data stream the integration creates has neither the mappings nor a pipeline). The index template in the file does that wiring: it composes the mappings and sets `index.default_pipeline`, so every event in the data stream goes through the pipeline. It is the same template `scripts/install.sh` installs for the Filebeat flow.

The mappings live in `logs-kea.dhcp@custom`. If you already keep something in a component template with that name, merge it with the mappings from this file first, because the `PUT` replaces it.

An index template only applies to backing indices created after it exists, and a data stream's mappings cannot be changed once documents are in. If the integration already ran and created `logs-kea.dhcp-default` before you pasted the file, its backing index already mapped `message` and `@timestamp` with dynamic types the template disagrees with, and Elasticsearch rejects a new backing index that conflicts with the mappings already in the stream — a rollover cannot pick the template up. Delete the stream; the agents recreate it under the template with the next Kea event:

```
DELETE _data_stream/logs-kea.dhcp-default
```

Use your namespace in place of `default`. If the stream holds documents you need, reindex them into a new stream first.

## 2. Custom Logs integration (Fleet)

1. Go to **Management > Fleet > Agent policies** and open the policy your Kea servers are enrolled in.
2. Click **Add integration** and choose **Custom Logs (Filestream)**. The older **Custom Logs** integration also works; its settings are at the end of this section.
3. Fill in the settings below and save. The agents pick up the change within a minute or so.

**Log file path.**

```
/var/log/kea/kea-*.log*
```

This reads every Kea log file:

- `kea-dhcp4.log`, `kea-dhcp6.log` and `kea-dhcp-ddns.log`.
- `kea-ctrl-agent.log`, on Kea releases older than 2.7.2. From 2.7.2 the daemons serve the API themselves and kea-ctrl-agent is not used.
- Any file a child logger writes to. A logger such as `kea-dhcp4.leases` given its own output file writes only there, so its events never reach `kea-dhcp4.log`. The Ansible role [ansible-role-kea_dhcp](https://github.com/jmaughmer/ansible-role-kea_dhcp) sets these up with `kea_dhcp4_extra_loggers` and the like.

The `*` after `.log` also reads Kea's own rotated files (`.log.1`, `.log.2`, ...), so nothing is lost when Kea rotates a file in the middle of a read. Kea's forensic (legal) log files end in `.txt` and are not read.

**Excluded files.** Kea 3 keeps an empty `.lock` file next to each log. Skip those and any compressed files. If your integration has an **Exclude files** field, enter `\.gz$` and `\.lock$` there. Otherwise add this to **Custom configurations**:

```yaml
prospector.scanner.exclude_files: ['\.gz$', '\.lock$']
```

**Dataset name:** `kea.dhcp`

This name must be exact. It makes the integration write to the `logs-kea.dhcp-<namespace>` data stream, which is what the mappings, the data view and the dashboard expect.

**Namespace:** leave it as `default`, or use your own. The dashboard reads every namespace.

**Ingest pipeline.** Optional. The index template from step 1 already sets the data stream's `default_pipeline` to `logs-kea.dhcp`, which is what routes events through the pipeline once a backing index is created under it. If your version of the integration has an **Ingest pipeline** field, entering `logs-kea.dhcp` there parses events right away, including on a backing index created before the template was installed; a `default_pipeline` only reaches backing indices created after it. Leave the field empty otherwise.

**Parsers.** In debug mode, Kea writes packet dumps over several lines. Every Kea event starts with its timestamp, so this rule joins the extra lines onto the event they belong to:

```yaml
- multiline:
    type: pattern
    pattern: '^\d{4}-\d{2}-\d{2} '
    negate: true
    match: after
```

If your version has no separate **Parsers** box, put it in **Custom configurations** under a `parsers:` key instead.

**Processors.** Kea writes local time with no time zone. `add_locale` records the server's time zone so the pipeline converts the timestamps correctly. Without it, the pipeline assumes UTC.

```yaml
- add_locale: ~
```

Again, if your version has no **Processors** box, put it in **Custom configurations** under a `processors:` key.

### Older "Custom Logs" integration

Use the same path, dataset name and namespace. It has no Ingest pipeline field and needs none: the index template's `default_pipeline` routes the events through `logs-kea.dhcp`. The exclusions, multiline and processor settings go in **Custom configurations**:

```yaml
exclude_files: ['\.gz$', '\.lock$']
multiline.type: pattern
multiline.pattern: '^\d{4}-\d{2}-\d{2} '
multiline.negate: true
multiline.match: after
processors:
  - add_locale: ~
```

If you followed an older revision of this guide and its block contains `pipeline: logs-kea.dhcp`, you can drop that line.

### File permissions

Elastic Agent runs as root by default and can read `/var/log/kea/`. If you run the agent unprivileged, give its user read access to that directory.

## 3. Dashboard (Saved Objects)

1. Download [`kibana/kea-dhcp-dashboard.ndjson`](../kibana/kea-dhcp-dashboard.ndjson).
2. Go to **Management > Stack Management > Saved Objects**. Switch to the right space first if you use spaces.
3. Click **Import**, pick the file and keep **Automatically overwrite conflicts** selected. Then click **Import**.

This adds:
- the **Kea DHCP logs** data view (`logs-kea.dhcp-*`)
- the **Kea DHCP errors and warnings** and **Kea DHCP clients** saved searches
- 22 Lens visualizations
- the **[Kea DHCP] Overview** dashboard

## 4. Check it works

1. In **Discover**, pick the **Kea DHCP logs** data view. New events should show up within a minute of Kea logging something.
2. Search `tags : "kea_parse_failure"`. You should get no results. Any results are lines the pipeline couldn't parse. Their `event.original` and `error.message` show why.
3. Pick a lease event. It should have `event.action`, `client.mac` and `kea.lease.address` filled in.
4. Open **Dashboards > [Kea DHCP] Overview**.

## Troubleshooting

**Fields like `kea.lease.address` show as text, the dashboard panels are empty even though Discover has data, or Lens reports that `@timestamp` cannot be used for filtering.**
The data stream was created before the mappings existed, so its backing index mapped the fields dynamically with types the mappings disagree with — `@timestamp` as `text` instead of `date`, which is also why Lens cannot time-filter on it. A data stream's mappings cannot be changed, and Elasticsearch rejects a new backing index that conflicts with the ones already in the stream, so a rollover cannot apply the mappings to an existing stream. Delete it and let the agents recreate it under the template:

```
DELETE _data_stream/logs-kea.dhcp-default
```

Use your namespace in place of `default`. Documents in a deleted stream are gone; reindex them first if you need them.

**A dashboard panel reports that a field was not found, e.g. `client.hostname`.**
Lens only knows the fields in the data view's field list, which comes from the mappings of the indices behind the data view. An index template's mappings reach a stream's existing backing indices only at rollover, so a field this repository adds is absent from the mapping — and from every panel — until then. Request 4 of `install-fleet.txt` (and the mapping update in `install.sh`) adds the current mappings to existing streams right away; re-run the install, then pick **Refresh** on the data view's management page (**Stack Management > Data Views > Kea DHCP logs**) — the browser caches field lists and updates them every few minutes on its own. For `client.hostname` specifically, values only appear once a `HOST_CMDS_RESERV_ADD_SUCCESS` event (a reservation-add over the control API) has been indexed.

**Request 4 fails with `data stream timestamp field [@timestamp] has disallowed [ignore_malformed] attribute specified`.**
Fleet maps logs data streams with `index.mapping.ignore_malformed: true`, and a data stream's timestamp field cannot have `ignore_malformed` — Fleet's own templates map `@timestamp` with an explicit `ignore_malformed: false` for that reason. Older copies of `install-fleet.txt` mapped `@timestamp` bare in request 4's body; on a stream with the setting, Elasticsearch parses the field with the setting's `true` default, the validation rejects the whole request, and none of the release's new fields apply. The current file leaves `@timestamp` out of the body — every backing index already maps it — and the component template maps it with an explicit `false` for the indices created later. Paste the updated file again; the stream's mapping is fine either way.

**Request 4 fails with `Mapper for [event.dataset] conflicts with existing mapper: Cannot update parameter [value] from [kea.dhcp] to [null]`.**
The stream's backing indices map `event.dataset` as a `constant_keyword` with a value — Fleet's dataset templates map it that way — and Elasticsearch cannot change a `constant_keyword`'s value on an existing index. Older copies of `install-fleet.txt` re-sent the field without the value in request 4's body, and the one conflict rejected the whole request, so none of the release's new fields applied. The current file leaves the `constant_keyword` fields (`event.module`, `event.dataset`) out of the body; the pipeline sets both on every document anyway. Paste the updated file again — the stream's mapping is fine either way.

**Documents have `message` but no `event.code` or `log.level`.**
The events aren't going through the pipeline. Check that `GET _index_template/logs-kea.dhcp` exists and composes `logs-kea.dhcp@custom` with `index.default_pipeline: logs-kea.dhcp` — it is request 3 of `install-fleet.txt`. If the data stream was created before the template was installed, replace it as described in the item above: the default pipeline only reaches backing indices created under the template. To parse events immediately on the current backing index, set `logs-kea.dhcp` in the integration's **Ingest pipeline** field (Custom Logs (Filestream) only).

**Times are off by a few hours.**
`add_locale` is missing from the integration's processors, so the pipeline treated Kea's local time as UTC.

**Packet dumps show up as many one-line events.**
The multiline parser is missing from the integration.

**Lease panels are empty, but other Kea events arrive.**
A child logger such as `kea-dhcp4.leases` writes to its own file, and the integration doesn't read it. Use the `/var/log/kea/kea-*.log*` path from step 2.

## Upgrading

When this repository changes the pipeline or mappings, paste the updated `install-fleet.txt` into Dev Tools again and send it. Request 4 adds newly introduced fields to the data stream's existing backing indices right away; without it, they would only arrive at the next rollover, and panels using them would report the field as not found until then (Troubleshooting above, including the `event.dataset` conflict entry). Its body leaves the `constant_keyword` fields (`event.module`, `event.dataset`) and the data stream timestamp field (`@timestamp`) out: a backing index may already map the former with a value Elasticsearch cannot change, and on a Fleet stream the latter parses with the `index.mapping.ignore_malformed` setting's `true` default, which the data stream timestamp validation rejects — one conflict rejects the whole request. A change that introduces a type conflict needs the stream replaced instead. Order also matters for a newly added field: send request 4 before the updated pipeline starts indexing. `client.ids` — every identifier a client event carries, collected for the dashboard's client control — must already be mapped `keyword` when the first document carrying it arrives; a document that gets there first maps it dynamically as text, a text field cannot be re-mapped as keyword afterwards, and the control's aggregation fails on the text field — that case needs the stream replaced, as a type conflict does. Documents indexed before the change can pick up the new field without a reindex: the pipeline derives it from the raw `message` line, which stays in every document, so `_update_by_query` with the pipeline re-derives it. Once request 4 has mapped the field and the new pipeline is installed, backfill `client.ids` with:

```
POST logs-kea.dhcp-*/_update_by_query?pipeline=logs-kea.dhcp&conflicts=proceed
{
  "query": {
    "bool": {
      "must_not": [{ "exists": { "field": "client.ids" } }],
      "should": [
        { "exists": { "field": "kea.client.hwaddr" } },
        { "exists": { "field": "kea.client.duid" } },
        { "exists": { "field": "client.ip" } }
      ],
      "minimum_should_match": 1
    }
  }
}
```

`conflicts=proceed` lets concurrently ingested events pass through instead of aborting the request — the default, `abort`, stops at the first version conflict on a live stream; add `&slices=auto` on a large one. At hundreds of thousands of documents, run it asynchronously: add `&wait_for_completion=false`, take the `task` id from the response, and watch `updated` against `total` with `GET _tasks/<task-id>`; `POST _tasks/<task-id>/_cancel` stops it, and the task outlives the Dev Tools tab. With slices the parent task's counters fill in as each slice completes. The request processes in scroll batches (1000 documents by default), so memory stays flat however many documents match. The query touches exactly the documents that carry an identifier but no assembled field, and the response's `updated` counts them; documents without client information are left alone. For the next field the pipeline adds, repeat with that field's name in place of `client.ids`. The recipe above adds a field no document carries yet; when a release changes the form of a field documents already have — as the MAC normalization did, moving `client.mac` and `client.identifier` to lowercase colon — drop the `must_not` clause and match the source fields instead, so every document with an identifier is re-derived: `"should": [{ "exists": { "field": "kea.client.hwaddr" } }, { "exists": { "field": "kea.client.duid" } }, { "exists": { "field": "client.ip" } }], "minimum_should_match": 1`. Re-import the dashboard NDJSON the same way, with overwrite on.

From pipeline 1.0.0 to 1.1.0, also change the integration's log file paths to the single `/var/log/kea/kea-*.log*` path, and add the exclusions from step 2.

The Dev Tools file now also installs the `logs-kea.dhcp` index template. Fleet does not create an index template for a custom dataset's name, so clusters that installed an older revision of the file have neither the template's mappings nor its `default_pipeline` on the data stream: paste the new file, then delete the data stream and let the agents recreate it (Troubleshooting above).
