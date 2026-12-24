# Cloud environments

The repo copy of each cloud environment's settings. Only Owner can create or
edit an environment (at claude.ai/code, environment selector under the message
box). These files are what he pastes; if the two ever differ, these files are
the intended state and the difference is a bug to fix. `ops/inventory.yaml` names every variable and
secret each one holds, and the daily watcher compares it with the real settings every Monday.

## bluebird-run

Every scheduled task and every Ask the Desk session runs here (Product
Document section 24). Level 1.2 writes it; ⚑ E6 creates it; ⚑ E7 adds the
Synoptic token.

| Setting | Value | File |
| --- | --- | --- |
| Name | `bluebird-run` | |
| Network access | **Limited**, with **Allow package managers** unticked (the old "Custom, default list unchecked") | |
| Allowed domains | Every line of the two files (some are `*.` patterns) | `bluebird-run/allowlist.txt`, `../policy/scout_hosts.txt` |
| Environment variables | `BLUEBIRD_ROLE=run` and the two Bash timeouts; plus `ECONET_HASH`, `MINUTE_PASSWORD`, `BLUEBIRD_FIRE_TOKEN_DESK` and `BLUEBIRD_FIRE_TOKEN_REQ`, typed by hand | `bluebird-run/variables.env` (never the typed ones) |
| Setup script | Checks Python 3.13 and uv, warms the uv cache from `uv.lock`, writes `/var/tmp/bluebird-setup.json`, always exits 0 | `bluebird-run/setup.sh` |
| Network secret | Synoptic token (below) | none: the value never enters the repo |

### Network secret: Synoptic

| Field | Value |
| --- | --- |
| Secret type | Body parameter |
| Allowed websites | `api.synopticdata.com` |
| Path prefixes | empty |
| Body parameters | Name `token`; Value: the Synoptic public token (Owner types it; never in chat, repo or logs) |

Synoptic's v2 API ignores a Bearer header but reads `token` from the query
string or from a form-encoded body. The proxy adds
the token to the body of form or JSON requests, and answers 502 to a request
that already carries a `token` key (run 3 tried a placeholder in the query).
So Bluebird calls Synoptic as a form POST (`application/x-www-form-urlencoded`)
with its parameters in the body and no token anywhere; no session can read
the real token.
Fallback if this fails: an environment variable (the plan's fallback).

### Proof

In a standalone cloud session in `bluebird-run` (never a project thread):

```bash
python -m bb.envcheck
```

It checks allowed hosts are reached, off-list hosts (including default-list
hosts such as raw.githubusercontent.com and an unlisted NOAA bucket) are
refused, Synoptic returns data with no token in the request, `BLUEBIRD_ROLE`
is `run` and no Synoptic variable exists. It writes `ops/runs/<run_id>.json`.
Targets live in `bluebird-run/checks.json`; tests keep them consistent with
the allowlist.

## bluebird-context

Only the 7:05 am `bluebird-context` task (the Registrar) runs here. It is its own environment because
the role must be set where a session can't change it: `BLUEBIRD_ROLE=context` makes the hook apply the
narrowest tool list in Bluebird (ops/policy/context_tools.json: the Calendar, Gmail and Sheets read
tools by exact name, two files to write, six commands). The network reaches only the package hosts:
the Registrar never needs the web, so text in an email can't send anything anywhere.

| Setting | Value | File |
| --- | --- | --- |
| Name | `bluebird-context` | |
| Network access | **Limited**, with **Allow package managers** unticked | |
| Allowed domains | 3 exact hosts (packages, the Anthropic API) | `bluebird-context/allowlist.txt` |
| Environment variables | `BLUEBIRD_ROLE=context` and the two Bash timeouts | `bluebird-context/variables.env` |
| Setup script | The same as bluebird-run's | `bluebird-context/setup.sh` |
| Network secret | none | |

The task's connectors are chosen on the task itself: Google Calendar, Gmail and Google Sheets only.
Any other connector on the task fails the run visibly (bb.context tool check).

## example-models

Only `wn3-fetch` runs here: the one place that may talk to Google's forecast data. `BLUEBIRD_ROLE=wn3`, the two Bash timeouts, no setup script.
Allowed domains: `example-models/allowlist.txt`. Its two network secrets (the example-reader key, for Google's storage and its database) also open the
Google sites they belong to, so those are not on the list.

## bluebird-build

Build threads. No forecast run uses it. Its sites change with the work and aren't listed. It holds `BB_TESTFIRE_URL` and `BB_TESTFIRE_TOKEN` (start a test
run), `MINUTE_PASSWORD` and `MINUTE_UPDATE_PASSWORD` (the alert server), and a network secret for `compute.googleapis.com`.
