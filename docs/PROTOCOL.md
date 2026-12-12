# Sabha protocol

The contract between the **hub** (Python, runs on the Colab/Kaggle box next to the GPUs)
and the **web UI** (static files in `web/`, served by the hub). Both sides are written
against this file. If code and this file disagree, fix one of them in the same commit.

```
browser  <── HTTPS/WSS over a tunnel ──>  hub (aiohttp, one process)
                                           ├─ serves web/            (static, no auth)
                                           ├─ /api/*  REST           (token)
                                           ├─ /ws     event stream   (token)
                                           ├─ model registry + launcher (vLLM or any OpenAI-compatible URL)
                                           ├─ harness runs (dsh | mock | chat), one subprocess per run
                                           ├─ /api/research/*: reads the research daemon's data repo, queues commands for it
                                           └─ data dir: state.json, events.jsonl, workspaces/<mission_id>/
```

The hub does not implement an agent loop. Agent work is done by a harness
(DeepSeek Harness `dsh` in headless JSON mode). The hub starts runs, normalises
their events, stores them, and fans them out.

## 1. Auth

- One shared token. Source order: `--token`, env `SABHA_TOKEN`, else random (printed at start).
- REST: `Authorization: Bearer <token>`. WebSocket: `/ws?token=<token>`.
- Static files need no token. Everything under `/api` and `/ws` returns `401 {"error":"unauthorized"}` without it.
- The hub prints one link: `https://<tunnel-host>/#token=<token>`. The UI reads the token from
  `location.hash`, stores it in `localStorage["sabha.token"]`, and removes it from the URL.
- `--no-auth` is allowed only when bound to `127.0.0.1` (local demo). Then any or no token passes.

## 2. Entities

All ids are short strings (`m_`, `a_`, `ms_`, `t_`, `msg_` prefix + 8 hex). All times are epoch seconds (float).

### Model
```json
{ "id": "m_1a2b3c4d", "name": "Qwen3.5-27B",
  "kind": "chat",                       // chat | decision | embedding | custom | mock
  "base_url": "http://127.0.0.1:8000/v1",   // OpenAI-compatible root; "" for mock
  "served_name": "qwen27",              // the model id the endpoint expects
  "api_key_env": "",                    // name of an env var holding the key; "" = none
  "context_window": 24576,
  "extra_body": {},                     // merged into every chat request the hub itself sends (Talk, plans,
                                        // the chat harness), e.g. {"chat_template_kwargs":{"enable_thinking":false}}
  "status": "ready",                    // unknown | starting | ready | down
  "launch": null,                       // or { "cmd": "...", "env": {..}, "pid": 123, "started_ts": 0 }
  "notes": "" }
```
`kind` is a label for the UI except `mock`, which the hub answers itself (no GPU needed).

### Agent
```json
{ "id": "a_...", "name": "Lead", "role": "plans and reports",
  "persona": "system prompt text", "model_id": "m_...",
  "harness": "dsh",                     // dsh | mock | chat
  "hue": "sun" }                        // sun | coral | mint | sky | lilac | rose
```
`harness: chat` means no tools: a mission is one plain completion.

### Mission
```json
{ "id": "ms_...", "title": "short title", "prompt": "full task text", "agent_id": "a_...",
  "status": "running",
  "require_plan_approval": false,
  "plan": [ { "id": "p1", "text": "read the repo", "status": "done" } ],   // todo | doing | done | skipped
  "created_ts": 0, "started_ts": 0, "ended_ts": null,
  "result_text": "",                    // final answer, set when a run ends
  "error": "",
  "session_id": "",                     // harness session, used to resume
  "workspace": "workspaces/ms_...",     // relative to data dir
  "runs": 1,                            // how many harness invocations so far
  "stats": { "turns": 0, "steps": 0, "tool_calls": 0, "tool_errors": 0,
             "prompt_tokens": 0, "completion_tokens": 0 },
  "notes": [ { "id": "n1", "ts": 0, "text": "use pytest", "delivered": false } ] }
```

Status machine:
```
queued ──> planning ──> awaiting_approval ──(approve)──> running
queued ──────────────────────────────────────────────> running      (no approval asked)
running ──> done | failed | stopped
done|failed|stopped ──(resume / undelivered note)──> running
```
`title` defaults to the first ~60 chars of the prompt.

### Thread (Talk mode)
```json
{ "id": "t_...", "agent_id": "a_...", "title": "…", "created_ts": 0, "updated_ts": 0,
  "busy": false,
  "messages": [ { "id": "msg_...", "role": "user", "content": "hi", "thinking": "", "ts": 0,
                  "mission_id": null } ] }   // role: user | assistant | system
```
Snapshots (`/api/state`, `hello`) carry threads **without** `messages`; fetch them per thread.
A message with `mission_id` set is a mission card (dispatch notice or final report).

### Council
Several agents read one research paper in parts, then discuss it (`sabha/council.py`).
```json
{ "id": "c_...", "title": "paper title", "source": "2412.06769", "question": "what the human wants to know",
  "status": "discussing",               // fetching | reading | discussing | verdict | done | failed | stopped
  "note": "",                           // what it is waiting on, e.g. "searching the web: ..."
  "rounds": 2, "round": 1, "lookups": true, "lookups_used": 0, "chair_id": "a_...",
  "paper": { "title": "", "authors": [], "url": "", "abstract": "", "chars": 0,
             "sections": [ { "id": "s1", "title": "1 Introduction", "chars": 4604, "seat": 0 } ] },
  "seats": [ { "agent_id": "a_...", "section_ids": ["s1", "s2"], "part": "1 Introduction to 2 Related Work",
               "chars": 9138, "cut": false, "state": "idle" } ],   // state: idle | reading | speaking
  "messages": [ { "id": "cm_...", "role": "agent", "kind": "brief", "agent_id": "a_...", "round": 0,
                  "content": "", "thinking": "", "ts": 0, "meta": {} } ],
  "verdict": "", "error": "", "created_ts": 0, "ended_ts": null }
```
Message `kind`: `brief` (a seat's summary of its part), `say` (a discussion turn), `lookup` (web
results the hub fetched because a turn ended with `LOOKUP: <query>`; `meta` has `query`, `engine`,
`results`), `verdict` (written by the chair), `human`, `note` (hub notice). `role` is `agent`,
`human` or `system`. Snapshots carry councils **without** `messages`; fetch them per council.
The paper text itself stays on disk (`<data>/councils/<id>/paper.json`), never in an event.

Flow: fetch the paper and cut it at its section headings; give consecutive sections to the seats so
each carries about the same number of characters (`cut: true` when a part had to be trimmed to fit
the model's context); every seat writes a brief at the same time; then the seats speak in turn for
`rounds` rounds, each seeing its own part, the other briefs and the talk so far; then the chair
writes the verdict. Every turn is one plain chat completion, so the hub still has no agent loop.
A human message after the verdict starts one more round and a new verdict.

## 3. REST

JSON in, JSON out. Errors: `{ "error": "message" }` with a 4xx/5xx status.
Every mutation also emits the matching `*.updated` event, so the UI may treat the
REST response as an ack and the event as the source of truth.

| Method + path | Body | Returns |
|---|---|---|
| `GET /api/state` | | `{ app, system, models, agents, missions, threads, councils, seq_head }` |
| `POST /api/models` | Model fields (no id/status) | Model |
| `PATCH /api/models/{id}` | partial | Model |
| `DELETE /api/models/{id}` | | `{ok:true}` |
| `POST /api/models/{id}/launch` | `{ cmd, env? }` | Model (status `starting`) |
| `POST /api/models/{id}/stop` | | Model |
| `POST /api/models/{id}/probe` | | Model (status refreshed now) |
| `GET /api/models/{id}/log` | | `{ lines: [..] }` last 400 lines of the launch log |
| `POST /api/agents` / `PATCH /api/agents/{id}` / `DELETE /api/agents/{id}` | Agent fields | Agent / `{ok:true}` |
| `POST /api/missions` | `{ prompt, agent_id, title?, require_plan_approval?, thread_id? }` | Mission |
| `GET /api/missions/{id}` | | Mission |
| `POST /api/missions/{id}/approve` | `{ plan? }` (edited steps) | Mission |
| `POST /api/missions/{id}/stop` | | Mission |
| `POST /api/missions/{id}/note` | `{ text, interrupt? }` | Mission |
| `POST /api/missions/{id}/resume` | `{ text? }` | Mission |
| `DELETE /api/missions/{id}` | | `{ok:true}` |
| `GET /api/missions/{id}/events?since=0&limit=2000` | | `{ events: [..], more: bool }` |
| `GET /api/missions/{id}/files` | | `{ files: [ { path, size, mtime } ] }` (flat, relative paths, max 2000) |
| `GET /api/missions/{id}/file?path=rel/path` | | `{ path, size, truncated, text }` (text, max 200 KB) or `{ binary: true }` |
| `POST /api/threads` | `{ agent_id }` | Thread |
| `GET /api/threads/{id}` | | Thread with messages |
| `POST /api/threads/{id}/messages` | `{ content }` | `{ user: Message, assistant_id: "msg_..." }` |
| `POST /api/threads/{id}/stop` | | `{ok:true}` |
| `DELETE /api/threads/{id}` | | `{ok:true}` |
| `POST /api/councils` | `{ source?, text?, question?, agent_ids, rounds?, lookups?, chair_id? }` | Council. `source` is an arXiv id or any page or PDF link; `text` is pasted paper text. 2 to 6 agents, 1 to 4 rounds. |
| `GET /api/councils/{id}` | | Council with messages |
| `POST /api/councils/{id}/say` | `{ text, reply? }` | Council. The human speaks. On a finished council this starts one more round unless `reply` is false. |
| `POST /api/councils/{id}/stop` | | Council |
| `DELETE /api/councils/{id}` | | `{ok:true}` |
| `GET /api/councils/{id}/section?id=s1` | | `{ id, title, text }` one section of the paper |
| `GET /api/events?since=0&limit=2000` | | `{ events, more }` (all persisted events) |
| `GET /api/research[?mission=id]` | | Research overview, section 8 |
| `GET /api/research/agent/{tid}` | | One research agent (track), section 8 |
| `POST /api/research/summary/{tid}` | | `{ text, t, model, cached, fallback, error }` |
| `POST /api/research/command` | `{ cmd, track?, text?, topic?, title?, brief?, mode?, hours? }` | `{ ok, applied_by, command?, mission, daemon_alive, note }` |
| `GET /api/research/card/{arxiv_id}` | | `{ id, title, md, url }` one paper card as markdown |
| `GET /api/research/doc?kind=K[&track=tid]` | | `{ kind, track, mission, md, mtime }` |
| `GET /api/research/papers[?mission=id]` | | `{ mission, tracks: [{id,name,hue}], papers: [...] }` every card, compact (section 16) |
| `POST /api/research/refine` | `{ mission? }` | write the finished report of an ended run (section 16); 409 while it runs or with no model |

`app`: `{ name: "Sabha", version, demo: bool }`.
`system`: `{ platform: "colab"|"kaggle"|"local", started_ts, session_limit_s, data_dir, harnesses: { dsh: bool, mock: true, chat: true }, research: bool }`.
`research` is true when a research data repo is attached (section 8).
`harnesses.dsh` is true when the `dsh` binary is on PATH.

Notes and steering. `dsh` headless takes one task per process, so a note cannot enter a
live run. `POST …/note` stores the note. When the current run ends, undelivered notes are
joined and the hub starts a new run on the same `session_id` with that text. With
`interrupt: true` the hub stops the current run first, then resumes with the note.
`resume` does the same with an explicit follow-up text on a finished mission.

Plan approval. With `require_plan_approval`, the hub asks the agent's model for a short
plan with one plain chat completion (no harness), sets `mission.plan`, and waits in
`awaiting_approval`. `approve` (optionally with edited steps) starts the run, with the
approved plan appended to the task text. Without it the run starts at once and `plan`
fills in from the harness's own todo tool, if it uses one.

File access is confined to the mission workspace. Reject any `path` that is absolute or
escapes the workspace after resolving.

## 4. WebSocket `/ws?token=…&since=<seq>`

Server → client, one JSON object per text frame.

1. First frame: `{ "type": "hello", "seq_head": 1234, "state": <same as GET /api/state> }`.
2. If `since` was given and is lower than `seq_head`, persisted events with `seq > since`
   follow in order (at most 5000, oldest dropped).
3. Then live events.

Client → server: `{ "type": "ping" }` gets `{ "type": "pong", "ts": … }`. Nothing else.
The UI reconnects with backoff and passes the last `seq` it saw.

## 5. Events

Envelope:
```json
{ "seq": 1235, "ts": 1790000000.12, "type": "run.tool_call",
  "mission_id": "ms_…", "agent_id": "a_…", "thread_id": null, "data": { } }
```
Persisted events get an increasing `seq` and one line in `events.jsonl`.
**Ephemeral** events have `seq: 0`, are never stored or replayed.

### Entity events (persisted)
| type | data |
|---|---|
| `model.updated` | `{ model }` |
| `model.removed` | `{ id }` |
| `agent.updated` | `{ agent }` |
| `agent.removed` | `{ id }` |
| `mission.updated` | `{ mission }` full object, on every status / plan / stats / notes change |
| `mission.removed` | `{ id }` |
| `thread.updated` | `{ thread }` without messages |
| `thread.removed` | `{ id }` |
| `thread.message` | `{ message }` a complete message was appended (user, final assistant, or mission card) |
| `council.updated` | `{ council }` without messages, on every status / seat / round change |
| `council.removed` | `{ id }` |
| `council.message` | `{ council_id, message }` a complete council message was appended |

Stats-only `mission.updated` is throttled to at most one per second per mission.

### Run events (persisted, always carry `mission_id` and `agent_id`)
These mirror the `dsh --json` stream, so nothing the harness reports is hidden.

| type | data | from dsh |
|---|---|---|
| `run.started` | `{ run, harness, model_id, session_id, cwd, resumed: bool }` | `session` |
| `run.status` | `{ phase, turn, step?, usage?, reason? }` phase: `turn_start`\|`step_start`\|`step_end`\|`turn_end` | `status` |
| `run.thinking` | `{ text }` | `thinking` |
| `run.text` | `{ text }` | `text` |
| `run.tool_call` | `{ call_id, tool, input }` | `tool_call` |
| `run.tool_result` | `{ call_id, status, result, error? }` status: `completed`\|`error` | `tool_result` |
| `run.final` | `{ text, reason }` | `final` |
| `run.error` | `{ message }` | `error` |
| `run.stderr` | `{ line }` harness diagnostics, one line each | stderr |
| `run.ended` | `{ run, exit_code, ok, duration_s }` | process exit |
| `run.waiting` | `{ model_id, name, why }` the run is held until the agent's model leaves `starting` (at most 30 min) | hub |
| `plan.proposed` | `{ steps }` plan waiting for approval | hub |
| `human.note` | `{ note }` a note was stored | hub |
| `human.approved` | `{ steps }` | hub |
| `human.stopped` | `{}` | hub |

`usage` is passed through as the harness gives it. The hub reads token counts from it
leniently (`input`/`output`, `prompt_tokens`/`completion_tokens`, `inputTokens`/`outputTokens`).
A run is complete only when `exit_code == 0` **and** `final.reason.kind == "completed"`.
Unknown dsh event types are forwarded as `run.raw` with `{ raw }`.

### Ephemeral events (`seq: 0`)
| type | data |
|---|---|
| `sys.telemetry` | every 5 s: `{ gpus: [ { index, name, util, mem_used_mb, mem_total_mb, temp_c } ], cpu_pct, ram_used_mb, ram_total_mb, disk_used_gb, disk_total_gb, uptime_s, session_limit_s }` |
| `chat.delta` | `{ message_id, text?, thinking? }` streamed piece of an assistant reply; carries `thread_id` |
| `chat.done` | `{ message_id }` (the full message follows as a persisted `thread.message`) |
| `model.log` | `{ model_id, line }` launch log line |
| `council.delta` | `{ council_id, message_id, mkind, round, text?, thinking? }` streamed piece of a council turn; carries `agent_id`. The first one for a turn has no text and means the turn began. |

## 6. Harness adapters

A harness adapter is a class with one coroutine:
`async def run(self, ctx) -> None`, where `ctx` gives `mission`, `agent`, `model`, `task`
(text for this invocation), `cwd`, `session_id` (empty for a first run), `emit(type, data)`
and `stop_event`. It emits run events and returns when the process is gone.

### dsh
```
dsh --profile headless --patch <run_dir>/patch.yml --json [--session-id <id>] -      (task on stdin)
cwd  = the mission workspace
env  = DSH_HOME=<data>/dsh_home/<agent_id>   DSH_PERMISSION_MODE=danger-full-access
       SABHA_LLM_KEY=<key or "none">
```
`patch.yml` is generated per run from the agent's model:
```yaml
- id: llm-pi-ai
  config:
    providers:
      sabha:
        displayName: Sabha
        apiKeyEnv: SABHA_LLM_KEY
        api: openai-completions
        baseURL: <model.base_url>
        models:
          - id: <model.served_name>
            contextWindow: <model.context_window>
- id: agent-default-model
  config:
    provider: sabha
    model: <model.served_name>
```
Web access. dsh's own `web_search` needs a paid key, so the hub writes three key-free commands
into `<data>/bin` and puts that folder first on the run's `PATH`: `websearch "query"`,
`papers "query" [--new]` (arXiv) and `webread URL [--offset N] [--find WORD]`. They are thin
wrappers around `python -m sabha.webtools` (standard library only; search tries DuckDuckGo, then
Bing, then Wikipedia). A short note describing them is prepended to the first task text.

`DSH_HOME` is per agent, not per run, because `--session-id` only resumes a session stored
in the same home and the same cwd. The agent's `persona` is prepended to the first task
text. stdout is NDJSON (one event per line, lines up to 32 KiB, `final` unbounded), stderr
is `dsh:` diagnostics.

### mock
No GPU, no dsh. Plays a believable scripted run (thinking, bash / read / write / todo tool
calls, results, a final report) with human-scale delays, and writes a few real files into
the workspace so the file browser has content. Used for `--demo` and for UI work.

### chat
One streamed completion against the model, no tools. Emits `run.thinking` / `run.text` / `run.final`.

## 7. CLI

```
python -m sabha [--host 127.0.0.1] [--port 8787] [--data ./sabha_data] [--token T] [--no-auth]
                [--demo] [--tunnel none|cloudflared|ngrok] [--session-hours 12]
                [--research-repo DIR] [--model NAME=URL ...] [--no-think]
```
`--research-repo DIR` (default: env `SABHA_RESEARCH_REPO`) attaches the research daemon's data repo and turns on
the Research view (section 8). `--model NAME=URL` registers a server that is already running as a plain
`base_url` model (kind `chat`, served name = NAME); it is repeatable and skipped when a model called NAME exists.
`--no-think` gives those models `extra_body: { chat_template_kwargs: { enable_thinking: false } }`.
`scripts/research_hub.sh` starts the hub this way on the box next to a running daemon, with a fixed token, and
writes the link to `<research repo>/box_logs/hub_link.txt`.
`--demo` seeds a crew (4 agents on mock models) and starts two mock missions so there is
something to watch at once. `--tunnel cloudflared` downloads the cloudflared binary if
missing and prints the public link with the token in the hash.

## 8. Research view

The research daemon (`python -m sabha.research.run`, design in `docs/RESEARCH_PLAN.md`) is a separate
process. It owns a data repo: `<repo>/missions/<id>/{brief.md, plan.json, cards/, tracks/<tid>/, memory/, state/}`.
The hub is started with `--research-repo <repo>`. It only reads those files. It writes one thing: lines
appended to `missions/<id>/state/inbox.jsonl`, the daemon's command inbox. An "agent" in the Research view is
one track of the mission plan (`t1`..`t6`).

```
phone -> hub: POST /api/research/command -> state/inbox.jsonl -> daemon housekeeping loop (every ~15 s)
                                                                   -> state/inbox_applied.json + a `command` event
daemon threads -> research/live.py -> state/live.json (at most every 2 s, at least every 10 s) -> hub -> phone
```

### Files the two processes share (all under `missions/<id>/state/`)

| File | Written by | What |
|---|---|---|
| `live.json` | daemon | `{ ts, epoch, mission, pid, slots: { w0..w5, maint, seeds }, tracks: { tid: { weight, paused, saturated, low_rounds, unconsolidated } } }`. A slot is `{ kind: worker|maintenance|seeds, step, since, ts, ...}`. Worker steps: `fetch`, `gate`, `map` (with `i` of `n`), `reduce`, `verify`, with `paper`, `title`, `track`. Maintenance steps: `scouting` (with `track`, `query`, `via`), `snowballing`, `consolidating`, `report`, `synthesis`; seeds: `seeds`. Every slot rests at `idle`. The hub treats the daemon as down when `epoch` is older than 90 s. |
| `inbox.jsonl` | hub (append only) | One command per line: `{ id: "c_...", cmd, by, ts, ...fields }`. |
| `inbox_applied.json` | daemon | `{ ids: [every applied id], items: [last 60: { id, cmd, track, text, ok, result, sent, ts }] }`. |
| `directives.json` | daemon | `{ instructions: [{ id, track, text, ts }], focus: [{ id, track, topic, boost, ts }], paused: { tid: weight before } }`. |

### Commands (`POST /api/research/command`)

| `cmd` | Fields | What the daemon does |
|---|---|---|
| `instruct` | `track` (a track id or `"all"`), `text` (max 600 chars) | Adds a standing instruction. `memory.packet` prints the instructions of a track (and of `all`) near the top of every memory packet, so reading, scouting and consolidation all see them. |
| `focus` | `track`, `topic` (max 120 chars) | Adds a priority topic: scouting is told to search for it and matching papers get a queue boost. Reopens a saturated track and brings its next search forward. |
| `clear` | `track` | Clears that agent's context: drops its standing instructions and priority topics (also the validator's for that track), re-renders its digest from the claims ledger, resets its saturation and low-yield counters. Cards and the ledger are kept. With `"all"` this covers every track and the instructions addressed to everyone. |
| `pause` / `resume` | `track` | Sets the track weight to 0 in `state/weights.json` (no new papers, no scouting; a paper being read is finished) / restores the weight it had. |
| `mission` | `title`, `brief` (markdown), `mode` `queue`\|`preempt`, `hours` (0.5 to 12) | Writes `missions/<NNN-slug>/brief.md` with front matter `mode`, `hours`, `title`. `queue`: it starts when the current mission ends. `preempt`: the daemon finishes the papers in hand, syncs and switches to it; the old mission resumes afterwards. A brief the planner cannot plan is marked done with an `error` and skipped. |

Every command is applied once (by `id`) and logged as an event `{ kind: "command", id, cmd, track, text, ok, result }`.
STATUS.md lists standing instructions and the last 8 commands. If no daemon is working a mission (none running, or
`live.json` is stale), the hub writes the brief of a `mission` command itself (`applied_by: "hub"`); every other
command waits in the inbox, and the response says so (`daemon_alive: false`).

### `GET /api/research`

```jsonc
{
  "available": true,                 // false when the hub has no research repo (then only `hint` and `repo` are set)
  "repo": "/kaggle/working/sabha-research", "now": 1763250000.0,
  "missions": [ { "id", "status": "waiting|running|done", "error", "started", "title", "one_line", "tracks", "mode" } ],
  "mission": { /* the active one: same fields, plus */ "hours", "status_line", "status_age_s", "has_synthesis",
               "stats": { "cards", "queued", "reading", "rejected", "failed", "per_hour", "left_m", "errors" } },
  "daemon": { "alive": true, "age_s": 3 },
  "workers": { "total": 6, "busy": 4 },
  "agents": [ { "id": "t1", "name", "one_line", "hue", "weight", "paused", "saturated",
                "state": "working|idle|paused|saturated",
                "counts": { "carded", "queued", "reading", "rejected", "failed" },
                "now": [ { "slot": "w0", "kind", "step", "paper", "title", "i", "n", "query", "via", "since" } ],
                "last_card": { "id", "title", "t" }, "instructions": 1, "focus": 0, "pending": 0 } ],
  "team": [ /* busy slots that belong to no track: seeds, snowballing, synthesis */ ],
  "feed": [ { "kind", "track", "id", "ok", "t", "text" } ],          // last 12 events, newest first, in plain words
  "commands": { "pending": [ ... ], "applied": [ ... last 8, newest first ] },
  "standing": { "instructions": [ ... ], "focus": [ ... ] }            // those addressed to "all"
}
```
The active mission is the one whose `live.json` is fresh, else the running one, else the first that is not done.
`?mission=<id>` reads another one. Times `t`, `since`, `started`, `now` are epoch seconds.

### `GET /api/research/agent/{tid}`

The agent row above, plus `mission`, `daemon_alive`, `deliverable`, `questions`, `events` (its last 15, newest first),
`cards` (its last 8: `{ id, title, one_line, grade, quote_pass, causal, repo, t, secs }`), `queue` (next 5 papers),
`digest` (markdown), `report_head` (first 1800 characters) and `report_chars`, `standing`
(`{ instructions, focus }` for this track and for `all`), `board` (open questions addressed to it), `board_open`,
`pending_commands`, and `summary` (`{ text, t, model, fallback }` or null).

### `POST /api/research/summary/{tid}`

One plain chat completion to the model called `reader` (a registered model with that name or served name, else
`SABHA_READER_URL`, default `http://127.0.0.1:8002/v1`), thinking off, 340 tokens: 4 to 6 plain sentences on what
the agent did, built from its counts, live state, last 8 card one-liners and last 15 events. The answer is kept
for 5 minutes per agent (`cached: true`). If the model does not answer, the hub returns a summary built from the
counts with `fallback: true` and the reason in `error`.

### `GET /api/research/doc`

`kind` is one of `status` (STATUS.md), `digest` (DIGEST.md), `synthesis`, `brief`, and with `track=<tid>`:
`report`, `track_digest`, `assignment`. 404 when the file is not written yet.

## 9. Box, settings, taste and research runs started from the app

The notebook cell runs `sabha/box.py up`. It starts the hub (`--data <base>/sabha_data`) and a detached
supervisor, which writes `<data>/boot.json` every few seconds while it installs the tools and starts the vLLM
servers of `<data>/run/layout.json` (section 11; on first boot the catalog's default for the GPUs: on 2x T4,
deep = Qwen3.5-9B AWQ on GPU 0, port 8001, and reader = Qwen3.5-4B on GPU 1, port 8002). It registers each model
(`served_name` = `deep` / `reader`, `extra_body` turns thinking off for Qwen) and, once, a default crew of four agents.

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/api/boot` | | `{present, ready, stage, note, alive, age_s, gpus, steps:[{id, short, label, status, detail, secs, expect_s}]}`. `present:false` = the hub was not started by the launcher. Step status: `waiting`, `running`, `downloading`, `starting`, `ready`, `done`, `failed`. |
| GET | `/api/settings` | | `{git_repo, tavily_key:{set, hint, source}, hf_token:{…}, git_token:{…}, search, git_sync}`. A key never comes back, only `set` and its last 4 characters. |
| PUT | `/api/settings` | any of `tavily_key`, `hf_token`, `git_repo` (`owner/name`), `git_token`; `""` clears | same as GET. Stored in `<data>/settings.json` (mode 600); the Tavily key goes into the hub's environment at once (web tools, dsh runs and the research daemon inherit it). |
| GET | `/api/taste` | | `{taste, loves:[…], topic, hours, mode, wave_min, updated}` |
| PUT | `/api/taste` | any of `taste` (≤ 6000 chars), `loves` (list or text; arXiv ids are pulled out of links, other lines kept as titles), `topic`, `hours` (0.5 to 12, or 0 = until the session ends), `mode` (`instant` \| `continuous`), `wave_min` (0 = automatic) | same as GET |
| POST | `/api/research/start` | optional taste fields (saved first) | the run status (below) plus `title`, `note`. 400 when the question is shorter than 12 characters, 409 when a run is going or no model served as `deep`/`reader` is ready. |
| POST | `/api/research/stop` | `{mode: "finish" \| "now"}` | the run status. `finish` sends the daemon a `finish` command: final reports and synthesis from what is in hand, then it ends. `now` stops it at once. |
| GET | `/api/research/export/{mission}` | | a zip of the mission folder (brief, taste, plan, cards, track reports, ledgers, synthesis). Accepts `?token=` because a download link sends no header. |

Run status, also under `run` in `GET /api/research`: `{running, mission, started, until, hours, mock, mode,
wave_min, finishing, ended, how, git_sync, log}`. `mode` is `instant`, `continuous` or `one pass` (a continuous run
too short for waves).

Run shape: **instant** = 0.34 h, 2-3 tracks, no waves. **continuous** = the hours asked for (0 = until 15 min before
the session ends, capped by what is left), cut into waves of `wave_min` minutes, automatic = 20 (≤ 1.5 h), 30
(≤ 3 h), 45 (≤ 6 h) or 60. The brief's front matter carries `run`, `tracks`, `wave_minutes`; the daemon gets
`--wave-min`. Section 12 has what happens at each wave.

Start writes `missions/<NNN-slug>/{brief.md, taste.md, loves.json}` under the research home (`<data>/research`, or
`--research-repo`) and starts, detached, `python -m sabha.research.run --mission <id> --once` (in demo mode
`sabha.research.mock`), the arXiv harvester and the embedding index. Their pids live in `<data>/run/research.json`,
so a restarted hub finds a run that is still going. The taste reaches the planner (through the brief), System-1
triage, the reader's gate, every card (`why_it_matters`, shown as "Why it matters to you"), the memory packet of
every deep step, the track reports and the synthesis. Loved papers are queued first. Git sync runs only when the
research home is a git checkout: the hub makes it one at Start when a repo and token are set.

## 10. Memory and Talk

`sabha/recall.py` turns everything the box did into one searchable memory: research runs (`research:<mission>`), their
syntheses, track reports and digests (`synthesis:`, `report:<mission>/<track>`, `digest:`), paper cards
(`card:<mission>/<arxiv id>`), councils (`council:<id>`), Work missions with their final report and text files
(`mission:<id>`), earlier Talk chats (`chat:<thread>`) and the research taste (`taste`). Folders listed in
`SABHA_MEMORY_DIRS` (os.pathsep separated, each holding `missions/`) are searched too, e.g. an older research repo.
The index is rebuilt whenever something new lands. Search is BM25 over words with a title boost.

| Method | Path | Answer |
|---|---|---|
| GET | `/api/memory/search?q=…&kind=card,report&k=8` | `{hits:[{id, kind, title, score, snippet, chars}]}` |
| GET | `/api/memory/doc?id=…&part=1` | `{id, kind, title, part, parts, text}` (6000 characters a part); 404 for an unknown id |

A Talk reply (real models) gets a system prompt with the agent's name, role and persona, how to talk (understand
first, say a short plan, then do it; never invent; long work becomes a mission), a catalogue of what the box
remembers and the owner's taste. Before the model is called, the hub searches memory for the owner's message and
adds the matching snippets. The request carries four read-only tools: `search_memory {query, kind?}`,
`read_memory {id, part?}`, `web_search {query}`, `read_page {url, find?}`; up to 6 rounds of tool calls per reply.
A reply that only announces a lookup is nudged once to make it. A server that refuses `tools` gets plain chat.
Each lookup is streamed as `chat.delta {message_id, step:{tool, label, result, id?, url?}}` and kept on the final
message as `steps: [...]`.

## 11. Models catalog: which model serves which role (`sabha/catalog.py`)

`<data>/run/layout.json` = `{servers:[{role, hf, name, label, family, gpus:[…], tp, port, util, ctx, seqs, dtype,
tool_parser, reasoning_parser, mm, no_think, weights_gib, fits, why}], by, ts}`. The supervisor re-reads it every few
seconds; a server whose fields changed is stopped (`serve.sh stop`), its weights are fetched, and it starts again
with `CUDA_VISIBLE_DEVICES=<gpus>`, `--tensor-parallel-size <tp>`, `--dtype <dtype>` (float16 on a T4, auto on
newer GPUs; Triton attention only on fp16). Two servers on one GPU start one after the other. A role that is not
served (one model for every role) gets its hub entry pointed at the deep server, so agents seated on it keep
working; research then runs with `SABHA_READER=deep`. Each role's context window reaches the daemon as
`SABHA_CTX_<ROLE>`.

Fit per server: weights / tp + the KV cache of one full-length request (KV per token from config.json: full-attention
layers x KV heads x head dim x 2 x 2 bytes, MLA from `kv_lora_rank`) + overhead (1.5 GB + 1.5 % of the weights,
+0.4 GB with tensor parallel) ≤ GPU memory x util (0.90 on GPUs under 30 GB, else 0.92) x share. `yes` leaves room
for three full requests, `tight` for one (the context may be halved down to 8k to fit), `no` does not fit or the GPU's
compute capability is too low (FP8 / MXFP4 / GPTQ-Marlin need 8.0, NVFP4 needs 10.0).

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/api/catalog` | | `{gpus:[{index, name, mem_mb, sm}], layout, presets:[{id, title, why, fits, servers}], models:[{hf, label, family, weights_gib, kv_kib, min_sm, max_ctx, note, curated, solo:{fits, tp, gpus, util, ctx, free_gib, why}, seats:{deep?, reader?}}], demo}`. Layout servers carry `status`/`detail` from the boot strip. Demo mode reports two demo T4s. |
| GET | `/api/catalog/search?q=` | | `{models:[…]}` the same shape. Text = Hugging Face search (text-generation and image-text-to-text, by downloads; GGUF, MLX, EXL, NVFP4, ONNX and bnb repos left out). `owner/name` = one lookup with the real size and config. |
| POST | `/api/catalog/use` | `{preset}` or `{hf, as: "solo" \| "deep" \| "reader"}` | `{layout, note, why}`. 409 when it does not fit (the answer says why), or when the seat does not exist. |

## 12. Continuous research: waves (`sabha/research/waves.py`)

`state/waves.json` = `{n, wave_s, started, ends, closed, history:[{n, started, ended, cards, headline, memory}],
plan_changes}`. A wave turns over when its time is up or when every active track is saturated with nothing queued
(after 8 minutes), never when less than 0.4 of a wave is left before the final reports. The turnover, in the deep
model's one maintenance thread while the readers keep reading: fold the wave's last cards into the ledgers; write
`waves/wNN.md` (HEADLINE line + What we found, What changed in what we believe, Dead ends, What the next wave should
do); rewrite `knowledge.md` (Answer so far, Established, Contested, Open questions, Dead ends, Next directions;
≤ 7000 chars); tend long-term memory (≤ 5 ops); re-plan `plan.json` (`keep` / `refocus` / `retire` per track, up to
2 `new` tracks, at most 6 active; new questions carry `wave`, retired tracks keep their cards and get `retired: n`);
refresh `state/longmem.txt`; reset saturation; rebuild `REPORT.md`; log `wave` and `replanned` events and a line in
`state/notify.jsonl`. At the end the last wave is closed the same way (no re-plan), the synthesis gets the knowledge
and every headline first, and `REPORT.md` puts the answer on top.

Every agent prompt (the memory packet) now carries, after the track and the taste: the answer so far, the open
questions and the dead ends from `knowledge.md` (≤ 1400 chars) and the long-term memories picked for the mission
(`state/longmem.txt`, ≤ 1300 chars). Both change only at a turnover, so the prompt prefix stays stable for the
server's prefix cache within a wave.

`GET /api/research` mission fields added: `has_report`, `has_knowledge`, `waves` (the object above, `{on:false}` for
a run without waves); agent rows add `retired`, `since_wave`. Docs: `kind=living` (REPORT.md), `kind=knowledge`, `kind=notebook`
(NOTEBOOK.md), `kind=final` (final.md); fields `has_notebook`, `has_final`, `refining` (section 16).

## 13. Long-term memory (`sabha/research/longmem.py`)

`<data>/memory/` (env `SABHA_LONGMEM` overrides): `MEMORY.md` (index: `- [name](file) (type) description`) and one
`<slug>.md` per memory with front matter `name, description, type, created, updated, source, uses`. Types: `owner`,
`lesson`, `fact`, `source`. The owner's taste becomes the `owner-research-taste` memory at every run start. The
gardener never deletes an `owner` memory; above 160 memories the least used, oldest non-owner ones go. Retrieval is
BM25 with name and description weighted 3x. Talk's memory search indexes them as `longmem:<name>` and living reports
as `living:<mission>`. The export zip carries them under `longterm-memory/`.

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/api/longmem?q=` | | `{home, types, memories:[{name, type, description, updated, source, uses, score?}]}` (all, or the 30 best for q) |
| GET | `/api/longmem/{name}` | | the memory with `body`; 404 when missing |
| PUT | `/api/longmem/{name}` | `{type, description, body}` | the memory (the owner writes one) |
| DELETE | `/api/longmem/{name}` | | `{ok:true}`; 404 when missing |

## 14. Alerts (`sabha/notify.py`)

`<data>/notify.json` (mode 600): `{ntfy:{topic, server, level}, telegram:{bot_token, chat_id, level}, whatsapp:{provider, phone,
apikey, twilio_sid, twilio_token, twilio_from, level}, email:{host, port, user, password, to, level}, call:{provider, twilio_sid, twilio_token, twilio_from,
to, telegram_user, level}}`. Levels: `all`, `important` (link, run_done, problem, session_ending), `off`. Calls ring
only for run_done and problem. Kaggle / Colab secrets fill empty fields at boot (names in the README).

Events: `link` (from `__main__` as soon as the tunnel is up), `box_ready` (boot.json turns ready), `run_started`,
`wave` and `run_done` (from `state/notify.jsonl`, scanned every 15 s from a saved offset so a hub restart never
re-sends), `problem` (a run that ended without finishing), `session_ending` (30 minutes left).

Telegram is two-way: the hub long-polls `getUpdates` and answers only the saved `chat_id`. Commands: `/status`,
`/report`, `/research <question> [for N h | until end | instant]`, `/tell <instruction>` (an `instruct` for every
agent), `/finish`, `/stop`, `/link`, `/help`. The same parser (`Notifier.command`) serves any later two-way channel.

| Method | Path | Body | Answer |
|---|---|---|---|
| GET | `/api/notify` | | per channel `{ready, level, <field>: value or {set, hint} for secrets}`, plus `recent:[{channel, kind, title, ok, info, t, ms}]` |
| PUT | `/api/notify` | `{<channel>: {<field>: value, level}}`; `""` clears a field | same as GET. 400 for a bad level or an ntfy topic that is not 6-64 of `[A-Za-z0-9_-]`. |
| POST | `/api/notify/test` | `{channel?}` | `{results:[…]}`; 409 when the named channel is not set up |
| POST | `/api/notify/telegram/find` | | `{id, name}` of the newest chat that messaged the bot (saved as chat_id); 404 when none yet |

## 15. Nirmana: the workshop (`sabha/nirmana.py`, `web/js/nirmana.js`)

The sixth view (`#/nirmana`, key 6). Two halves: **Models** (what runs on the box) and **Flows** (models chained into a pipeline).

### Models

Nirmana edits the same `<data>/run/layout.json` as section 11; the box supervisor applies a change within seconds (start, restart
on a new signature, stop when a role disappears). Roles beyond `deep` and `reader` are `m3`, `m4`, ... on ports 8003, 8004, ...;
the supervisor registers each in the hub as `"<label> (<role>)"`. Removing `deep` or `reader` keeps their hub entries (the launcher
points them at a server that is left); removing an extra role deletes its hub entry and moves the agents seated on it to `deep`.
A GPU's servers share it: the `util` values on one GPU add up to at most 0.92.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/nirmana/forge` | | `{gpus:[{index, name, mem_mb, mem_used_mb, util_pct, share, free_share}], servers:[{role, hf, label, gpus, tp, port, util, ctx, max_ctx, ctx_fit, weights_gib, status, detail, model_id, live:{kv_pct, running, waiting, gen_tps, prompt_tps}, spark:[gen_tps…]}], by, hf_token}`. `live` comes from the server's `/metrics` at request time; `ctx_fit` is the longest context whose KV cache fits next to the weights. |
| POST | `/api/nirmana/plan` | `{hf, gpus, ctx, replace?}` | `{model, fits, why, share, gpus, ctx_fit, ctx, util}`. `hf` may be `owner/name` or a huggingface.co link. |
| POST | `/api/nirmana/load` | `{hf, gpus, ctx, replace?}` | `{role, server, note}`. The first free of deep, reader, m3…; 409 when it does not fit or the GPU is full. |
| POST | `/api/nirmana/models/{role}/ctx` | `{ctx}` | `{role, ctx, note}`; restarts that server. 409 above `ctx_fit`, 400 below 2048. |
| DELETE | `/api/nirmana/models/{role}` | | `{removed, note}` |
| POST | `/api/nirmana/try` | `{model_id, prompt, system?, max_tokens?}` | `{try_id}`; the reply streams as `nirmana.delta {try_id, text|thinking}`, then `{try_id, done, error, ttft_ms, ms, tokens, tps, prompt_tokens}` |

### Flows

A flow is `{id, name, blurb, stages:[{id, kind, title, model, agent, prompt, options:[{label, goto}], max_tokens}]}` (1-12 stages).
`model` is a hub model id or a role (`deep`, `reader`, `m3`) that follows whatever serves it. In `prompt`, `{input}` is the text
so far and `{start}` the run's input. Kinds:

- `decide`: the model answers `{"choice", "why"}`; each option's `goto` is `next`, `end` or another stage's title. The text passes
  through a gate unchanged. A stage some gate can jump to runs only when that gate picked it; after it the run goes on (branches merge).
- `think`: the model's answer becomes the text.
- `agent`: the text becomes a Work mission for `agent` (any crew agent when empty); the stage waits (at most 45 min) and passes on
  `result_text`. Stopping the run stops the mission.
- `search`: `webtools.search` for the text; `read`: `webtools.page_text` of the first link in the text.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/api/nirmana/flows` | | `{flows, templates, runs:[brief], kinds}` |
| POST | `/api/nirmana/flows` | flow | the saved flow (400 for a bad stage, a gate with fewer than two options) |
| PUT / DELETE | `/api/nirmana/flows/{id}` | flow / | the saved flow / `{ok}` |
| POST | `/api/nirmana/runs` | `{flow_id, input}` or `{flow:{name, stages}, input}` | the run (429 when four are running) |
| GET | `/api/nirmana/runs/{id}` | | the run |
| POST | `/api/nirmana/runs/{id}/stop` | | the run |

A run is `{id, flow_id, flow_name, flow, input, status: running|done|failed|stopped, current, output, error, ms, created_ts, ended_ts,
stages:[{id, title, kind, status: waiting|running|done|skipped|stopped, model, output, choice, why, goto, prompt, ms, ttft_ms,
tokens_in, tokens_out, mission_id, error}]}`, kept in `<data>/nirmana/runs/` (newest 200). Events: `nirmana.run {run}` (persisted, on
every stage change) and `nirmana.delta {run_id, stage_id, text|thinking}` (ephemeral, the streamed pieces).

## 16. The lab notebook and the finished report (`sabha/research/notebook.py`)

A run writes all the time, and refines at the end, so nothing the agents read is lost to a summary.

- **Notebook** (`state/notebook.jsonl`, rendered to `NOTEBOOK.md`). Entries `{kind, wave, ts, ...}`: `paper` (`id`,
  `track`, written by a reader the moment a card lands), `note` (`track`, `papers`, `text`, `idea`: after every
  consolidation the deep model writes a lab note under 220 words, what the new papers add, with their numbers, ending
  in one `Idea:` line), `wave` (`n`, `headline`, `cards`). A run from before the notebook gets one built from its
  event log the first time `kind=notebook` is asked for (papers and waves only).
- **Living report** (`REPORT.md`, rebuilt after every paper and note): the question, where we stand, the newest lab
  notes, every wave's chapter (each ends with the papers it read and their best numbers), a synthesis draft, and a
  table of every paper so far.
- **Finished report** (`final.md`, then `REPORT.md` = title + question + final.md + the wave log). Written by
  `refine()` after the final synthesis: the answer (5-8 sentences and `Confidence: high|medium|low, because ...`),
  5-8 key findings, a comparison table, 3-5 experiments worth running (hypothesis, setup, measure, what would change
  our mind, builds on), what is still open, how the run went, and the dossier: every paper with its architecture,
  training, losses, results table, quotes, limitations and compute. The prose parts are separate short calls with
  the papers first as the ground truth; the tables and the dossier come from the cards and never pass through a
  model. A title is asked for and kept in `state/report_title.txt`.
- Writing prompts (reports, chapters, the synthesis, the refine) use `WRITER_LESSON`, not the agents'
  `MEMORY_LESSON` (which says only JSON survives and made small models answer markdown requests with JSON). Any JSON
  that still comes back, fenced or bare, even cut off at the token limit, is turned into markdown (`unjson`).

`GET /api/research/papers` paper rows: `{ id, title, one_line, why, tracks, hue, best, results: [{metric, value,
setting, claim}], grade, relevance, submitted, model_type, wave, repo (verified only), method, limits, t }`, newest
first.

`POST /api/research/refine {mission}` runs backfill + refine + REPORT.md in a thread on the box's models; the
overview's `mission.refining` is `{running, started, error, done}` until the hub restarts.

The UI reads all of it in the report reader (`web/js/report.js`): Report, Notebook and Papers tabs, a contents rail
with scroll spy, citations as chips with the paper's short name that open a peek (line, best number, limitation,
card, arXiv, code), Download (.md) and Print (PDF). The run length is chosen on a dial (`web/js/timedial.js`): 15 min
to 12 h on a log scale, typed values like `1h 40m` kept exact, and a strip showing the waves and when the finished
report arrives. `taste.hours` accepts 0.25 to 12 (0 = until the session ends).

### Publication dates

Everything the agents read carries its date. Papers: `published` (the first arXiv version's date, else the month in
the id) on `/api/research/papers` rows, agent cards and queue rows, the notebook (`Published 30 Oct 2024 · read 19 Nov
2026 at 15:22 UTC`), the comparison table, the dossier, the wave chapters, the fetch line in the live feed, and every
paper brief a model reads (the refine prompt asks it to say when a result is old). Web: `webtools.search` hits have
`date` (from Tavily, Brave or Serper, or an arXiv link's month; '' when the engine gives none), and `page_text` puts
`Published: <date>` first when the page declares one (meta tags, JSON-LD `datePublished`, `<time datetime>`). Talk's
`web_search`/`read_page`, the council's lookups and Nirmana's search stage show it.


## 17. The research library (`sabha/library.py`, `web/js/library.js`)

The Research view has a sidebar, like a chat app's: **New research** (opens the question form), a search box, and
every research grouped by when it ran (Running, Today, Yesterday, Previous 7 days, Previous 30 days, then by month).
Titles filter as you type; after a short pause `GET /api/library/search?q=` searches the full text of every report
and notebook on the box and the matches come back with a snippet. Picking a run on this box shows it in the main
pane; picking a report kept only in GitHub opens its saved page right there. **Browse the library** shows the covers.
The sidebar folds away on a wide screen (remembered) and is a drawer on a phone.

A finished report is kept the moment the reader shows it: the reader posts its standalone page (the same one Save
page downloads, which follows the viewer's light or dark preference) and the hub stores `report.html`, `report.md`,
`notebook.md` and `meta.json` in `<data>/library/<lid>/`, where `lid` = the mission's start date + its id (a new box
numbers missions from 001 again; the date keeps them apart). With a GitHub repository and token (settings `git_repo`
+ `git_token`, the Library's Connect form, or the `SABHA_GIT_REPO` / `SABHA_GIT_TOKEN` secrets) the same files go to
`library/<lid>/` in that repository through the contents API, and `library/index.json` lists them. A fresh box reads
that index, so reports from earlier boxes stay in the Library and open from GitHub.

| Method & path | Body | Returns |
|---|---|---|
| `GET /api/library` | | `{ entries: [...], github: { on, repo, error } }` |
| `GET /api/library/search?q=` | | `{ q, hits: [{ lid, live_mission, title, snippet, score, in_github, started }] }` (all words must match) |
| `POST /api/library/save` | `{ mission, html }` | the entry; `pushing: true` while it goes to GitHub |
| `GET /api/library/{lid}/html[?token=T]` | | the kept page (`text/html`); the token may ride in the link so it opens in a new tab |

Entry fields: `lid, mission, title, question, one_line, started, papers, waves, tracks, hours, status, final, saved_at,
digest, on_box, in_github, live_mission` (set when the run's folder is on this box: the cover opens the live reader).

## 18. Your profile, keys and the default models

The avatar in the top bar opens **Your profile**: a name and a line about you (plain text, `settings.json` fields
`name`, `about`, returned in `GET /api/settings` as `profile`) and the keys: GitHub (repository + token), Tavily,
Hugging Face, Brave, Serper. Keys follow the rules of section 9: sent once, never returned (set + last four), kept in
`settings.json` (mode 600) and the hub's environment, never written into reports, exports, the library or GitHub.
Notebook secrets with the same names (`SABHA_GIT_REPO`, `SABHA_GIT_TOKEN`, `TAVILY_API_KEY`, `HF_TOKEN`,
`BRAVE_API_KEY`, `SERPER_API_KEY`) fill them on every new box.

| Method & path | Returns |
|---|---|
| `POST /api/settings/check-github` | `{ ok, kind: classic|fine-grained, repo, private, can_write, scopes, warnings[] }` or `{ ok: false, error }` |
| `POST /api/settings/forget` | settings with every key removed (the profile stays) |
| `GET /api/nirmana/default` | `{ mine, source, servers: [{role, hf, label, gpus, ctx}] }`: the setup a fresh box starts with |
| `POST /api/nirmana/default` | makes the box's current setup the default: `<data>/default_layout.json` and, with GitHub, `config/default_layout.json` |

`box.py up` imports the secrets first, then picks models: the saved layout of this session, else your default
(this box, then GitHub), else Sabha's preset (Qwen3.5 9B AWQ as deep, Qwen3.5 4B as reader on 2x T4).

New research empties the question field (the taste and loved papers stay). In Watch, the Everyone stream's left edge
drags to resize and a double-click folds it away (a tab brings it back); the width is kept per browser
(`sabha.watch.sizes`). The timeline keeps its fixed height at the bottom.

## 19. Relay to this box's model servers (multiKaggle worker)

`* /api/relay/{port}/{path}` forwards the request (method, query, body) to `http://127.0.0.1:{port}/{path}` and streams the
answer back unchanged (SSE passes through). Behind the hub token like every `/api` path. Ports 8000-8009 only (404 for
others, 502 when nothing answers). Another box uses it by registering a model with
`base_url = https://<this box's link>/api/relay/<port>/v1` and `api_key_env` naming an environment variable that holds
this box's token (two boxes started with the same `SABHA_TOKEN` use `api_key_env = "SABHA_TOKEN"`).

## 20. Linked boxes (`sabha/boxes.py`, Nirmana "Other boxes")

One hub uses the models of other Sabha boxes. `GET /api/box` = this box: `{id, link, platform, gpus, models:[{name,
served_name, port, status, context_window, concurrency}], ready, stage}` (its own servers only). `GET /api/boxes` =
`{me, hub, boxes:[{id, label, base, status: new|up|down, last_ok, gpus, models, added, via: added|joined, error}]}`
(tokens never leave the hub). `POST /api/boxes {link}` links a box by its link (`#token=` optional: default this hub's
token); its models become remote models `"<name> @ <label>"`, `base_url=<base>/api/relay/<port>/v1`,
`api_key_env=SABHA_BOX_KEY_<ID>` (set in the hub's environment from `<data>/boxes.json`, 0600), concurrency 16 on a
GPU of 40 GB or more. `POST /api/boxes/announce {link}` is the same, sent by a box started with `SABHA_JOIN=<hub link>`
(at once, again when its link changes, and every 5 min). `POST /api/boxes/hub {link}` tells a box where its hub is
(the hub sends it after a link change of its own). `DELETE /api/boxes/{id}` unlinks (removes its models here).
Every 30 s each box is asked `GET /api/box` (older boxes: `/api/state` + `/api/boot`); new models are registered,
models that vanish are kept (status goes down). Three missed polls: `status=down`, event `box.updated {box, what:
linked|moved|down|up}` (app toast) and a `box` alert (an IMPORTANT kind, never a call). Answering again: `up`.
The research engine routes over these models too (research/llm.py pool).

## 21. Conversations: every model exchange in full

Research writes `missions/<id>/state/calls.jsonl` (research/llm.py + trace.exchange); Council and Talk write
`<data>/exchanges/{council|talk}/<id>.jsonl` (sabha/exchanges.py: callers wrap `stream_chat` in `recording(path, **meta)`).
One row per model call: `{n, t, track (who asked: track / member / agent name), step, round?, asked, role, endpoint (model
name, box), remote, model, attempt, json, max_tokens?, system, input, output, thinking?, tool_calls?, tok, prompt_tok, secs,
error}`. Read: `GET /api/research/calls` and `GET /api/exchanges/{scope}/{id}` (`?before=&limit=&track=&step=&endpoint=&q=&errors=1`
-> `{total, matched, rows (previews), more, endpoints (per-model load), steps, tracks}`), one in full: `.../calls/{n}`,
`.../{id}/{n}`. App: the research reader's Conversations tab (`#/research/talk`), Council and Talk "Conversations" buttons.
`POST /api/box/update {models?, hub?}` (section 20): git pull, then restart this box's model servers and/or hub.

## 22. Agent tools and environment (`sabha/harness/dsh.py`)

Every dsh mission gets `<data>/bin` first on PATH, with key-free commands the hub writes there: `websearch`, `papers`,
`webread` (sabha/webtools.py), `data`, `sql`, `docs`, `finding` (sabha/desktools.py, section 23-24) and `models`
(sabha/modeltools.py, section 26). Environment: `SABHA_DRIVE` (the drive folder), `SABHA_MISSION`, `SABHA_AGENT_NAME`,
`SABHA_HUB` (http://127.0.0.1:<port>) and `SABHA_AGENT_TOKEN`, a token derived from the hub's (HMAC) that opens
`/api/provision` and nothing else. The owner's `SABHA_TOKEN` is removed from the agents' environment. A desk mission
also gets `SABHA_DESK` (the job folder), `SABHA_DESK_TASK` and `SABHA_DESK_KEY` (section 24).

## 23. The drive (`sabha/drive.py`, Desk view left half)

Files the agents work on. `GET /api/drive` = `{files:[{name, size, kind: table|doc|other, status: uploading|queued|
ingesting|ready|failed, tables:[{name, rows, columns}], pages, error, source: upload|kaggle}], bytes, sync, queue}`.
Upload in chunks of at most 4 MB: `POST /api/drive/upload?name=&offset=&total=` with the raw bytes (the last chunk
answers `done: true` and queues the ingest). `GET /api/drive/file/{name}` downloads (also with `?token=` for a plain
link), `DELETE` removes, `POST /api/drive/file/{name}/ingest` reads it again, `GET /api/drive/table/{table}?limit=`
previews rows. Ingest: csv/tsv/json/parquet become Parquet through DuckDB; Excel through fastexcel (the header row is
found in the first 30 rows, names are made unique, "1,234" / "(300)" / "12%" become numbers), one table per sheet
named `<file>__<sheet>`; pdf, docx, pptx, txt, md and html become pages of text (docx tables become tables too). Each
table gets a profile (DuckDB SUMMARIZE: type, nulls, distinct, min, max, mean, 5 sample rows) in `catalog.json`, which
the tools read. Kaggle inputs under /kaggle/input are listed read-only. Cloud mirror: with a Hugging Face token with
write access (profile panel, or `HF_TOKEN`), files are pushed to the private dataset `<user>/sabha-drive` (or
`drive_repo`) and pulled back on a new box; `POST /api/drive/sync` pulls now.

## 24. Desk jobs: agents that work on the drive for hours (`sabha/desk.py`, `sabha/desk_api.py`)

`POST /api/desk/jobs {goal, files:[names], hours, workers (1-4), title?}` starts a job. The lead reads the files' profiles and
short documents, runs the hub's own health scan (duplicate rows, columns at least half empty: findings by `hub`), and
plans tasks that each produce something checkable (summaries are refused, near duplicates dropped). Workers are dsh
missions sharing the job's `work/` folder. A worker records a finding only with the `finding` command, which runs its
query and stores the real result, signed with the job's key (`SABHA_DESK_KEY`, HMAC over id, task, headline, claim and
queries). The hub verifies every finding: it re-runs the query (rows compared as a set), grounds each number in the
claim in the fresh result (by the claim's own rounding, 0.5 %, or 2 % for k/M values), checks files parse and quotes
appear on the cited page. Score = 0.4 x reproducible + 0.6 x grounded; `verified` needs at least 0.85 and no
ungrounded number, `partial` needs grounding and reproducibility of at least 0.5 each, else `unverified`. A record
written into findings.jsonl by hand has no valid signature and is never verified (capped at 0.3); malformed records
are cleaned and cannot stop the job. A task's score (max x 0.7 + mean x 0.3 of its findings) goes to `rewards.jsonl`
with the prompt: `GET /api/desk/rewards` is the RL signal. Notes (`POST .../note {text}`) become tasks; a task with no
finding after 10 minutes is told to record what it has, and stopped at 25. `GET /api/desk/jobs/{id}` = `{job, tasks,
findings (with check), report, rewards}`; `POST .../stop {how: finish|now}`, `POST .../resume {hours}`,
`GET .../file?path=`, `GET .../export` (zip: report, findings with proof, tasks, built files; `?token=` works),
`DELETE`. Events: `desk.job`, `desk.finding` (ephemeral).

Copies that outlive the box: when the drive has a Hugging Face token, a running job is copied to the drive's dataset
every 10 minutes and once more when it ends, under `desk/<job id>/` (`report.md`, `findings.jsonl`, `checks.json`,
`tasks.json`, `rewards.jsonl`, `job.json` without the signing key, and `out/` files up to 50 MB). One commit per copy,
only files that changed. `box/status.json` (every 10 minutes) holds the time, the hub's address WITHOUT the token, and
the last 10 jobs with their stats: a Kaggle session ends at 12 h and takes `/kaggle/working` with it, so this is where
a run's results and its link are found afterwards.

## 25. Voice (`sabha/voice.py`, `sabha/voice_server.py`, `web/js/voice.js`)

A separate server in its own venv (`/opt/voice`, set up by `scripts/voice_setup.sh`, about 4 minutes) on
127.0.0.1:8009: Kokoro-82M (fast, Apache 2.0, English, Hindi and more), Chatterbox (the most human, MIT, voice cloning
and an exaggeration knob) and Whisper large-v3-turbo; each model goes on the GPU with the most free memory, else the CPU.
`GET /api/voice` = `{installed, running, setting_up, engines:{kokoro|chatterbox|whisper: {loaded, device, error}},
voices:{engine: [{id, name, lang, gender}]}, settings, styles, setup_log}`. `POST /api/voice/setup` installs or starts
it. `PUT /api/voice/settings {engine, voice, speed, exaggeration, auto_speak, style: natural|calm|energetic|brief,
stt_lang, host_a, host_b}`. `POST /api/voice/tts {text, engine?, voice?, speed?}` answers audio (mp3, else wav),
`POST /api/voice/stt` takes any audio and answers `{text, seconds}`, `POST /api/voice/clone?name=` takes 10 to 30 s of
speech and answers `{voice}` for Chatterbox, `POST /api/voice/load {engine}`. Talk: `POST /api/threads/{id}/messages`
with `voice: true` (the owner spoke) adds the speaking-style rules to the reply's system prompt. The app records with
silence detection, sends the words, and speaks the reply sentence by sentence while it streams; voice mode is the same
hands-free, with barge-in. Listen: `POST /api/voice/listen {source: desk|drive|text, id?, text?, minutes}` has the deep
model write a two-host script (Asha asks, Dev explains; thinking off), voices each line and joins them into one mp3;
`GET /api/voice/listen` lists them, `GET /api/voice/listen/{id}/audio` plays one (`?token=` works). Event `voice.listen`.

## 26. Models agents add (`sabha/provision.py`, `sabha/modeltools.py`, Nirmana "Added by agents")

`POST /api/provision {hf, kind?: llm|tool, task?, why?, by?, probe?: {prompt, expect}, ctx?}` (agents: `models add`).
`llm`: sized from Hugging Face, placed on the GPU with room in the layout and in real memory, loaded as an extra seat
(m3, m4, ...: never deep or reader), waited for (at most 30 min), then probed (17 x 23 = 391, plus the agent's probe:
`expect` must appear in the answer). Failing to start, or a wrong answer: the server is removed again and the record
says why with the end of its log; a failed start is tried once more with half the context. No room is a `no_room`
answer: the owner's models are never removed to make room. Unused for 4 hours: removed. `tool`: a small Hugging Face
model for one task (text-classification, token-classification, zero-shot, feature-extraction, sentence-similarity,
summarization, translation, question answering, fill-mask, image-to-text, image classification, object detection,
speech recognition, document QA; under 3 GB, not gated) downloaded and run once on a sample in a separate process
(`python -m sabha.modeltools selftest`). Record: `{id, hf, kind, task, why, by, status: queued|sizing|loading|testing|
ready|failed|no_room|removed, steps:[{t, text}], role, test: {probes:[{prompt, expect, answer, ok, seconds, tok_s}]} or
{output, device, load_s, run_s}, error, last_used}`. `GET /api/provision` = `{models, served (the box's language models
by role), keep_idle_s}`, `GET /api/provision/find?q=&kind=&task=`, `GET/DELETE /api/provision/{id}`,
`POST /api/provision/{id}/test`, `POST /api/provision/ask {model: role or id, prompt, system?, max_tokens?, think?}`
= `{model, text, seconds, usage}`. `models run OWNER/NAME` runs a ready tool model in the agent's own process over
`--text`, a `--sql` result or a `--file` column, and with `--out` writes every row with `model_label`/`model_score`,
`model_output` or `embedding`. Event `provision` (ephemeral).

## 27. Specialists: Sabha hires a model for a task (`sabha/specialists.py`, `sabha/bay.py`, `sabha/specialists_api.py`, Nirmana "Specialists")

The deep model is the orchestrator and never does the task itself. A job: profile (task -> engines, Hugging Face
task tags, 10-14 search phrases; HF search matches words inside model ids) -> search (~36 searches by words, tag and
downloads/likes/trendingScore, then a second round the orchestrator plans from what came back) -> filter (library
transformers, not gated, no custom code, no quantized copies, fits a T4 for its engine) and rank by downloads, likes,
hits and recency -> read the top 16 cards and configs (meta, model-index results, score lines, labels, usage, chat
template) -> choose 3 with evidence -> brief: the successor's plan, context and spec (engine fields, label_map /
type_map onto the task's own labels) -> trial on the bay GPU (`python -m sabha.bay run`, engines classify, zeroshot,
tokens, seq2seq, chat, asr, ocr, vlm; jobs of 60 inputs or fewer run whole in the trial) -> the orchestrator reads
the answers and keeps, fixes (spec changes, maps, an engine that fits the tag) or switches; a load failure is shown
to it too -> run -> review -> report. Output contract `{kind: label|entities|number|code|text, labels?, types?, note?}`
turns model answers into task answers (`finalize`). Files in `<data>/specialists/<id>/`: request.json, job.json,
exchanges.jsonl, profile.json, candidates.json, cards.json, brief.md, spec.json, inputs.jsonl, outputs.jsonl,
report.md. `<data>/specialists/roster.json` keeps every hired specialist (spec, maps, score) and the choose step sees
the ones hired for the same output kind. The bay GPU is `SABHA_BAY_GPU` (default 1). Examples with known answers (up
to 8) run with every trial as ids `ex:<id>`: the reviewer sees the specialist's answers next to the correct ones and an
agreement score (`agreement`: label/number exact, entities F1, text character 3-gram F1, code unscored); when every
candidate is turned down, the best agreement wins the bake-off.

`GET /api/specialists` = `{jobs: [{id, title, status, created, updated, n, hired, engine, summary, last}], running,
queue, roster}`. `POST /api/specialists {brief, texts?: list or one per line, files?: [drive paths, a folder takes
its audio/images/text files, csv/xlsx/parquet/jsonl take column], column?, output?, title?, modality?, examples?: [{input, answer}] or "input => answer" lines}` = `{id,
status: queued, n, position}` (one job at a time). `GET /api/specialists/{id}` = `{job, brief_md, report_md,
answers: first 200 [{id, answer, raw, err, input}]}`. Status: queued, starting, searching, reading, choosing,
briefing, trial, reviewing, done, failed. Event `specialist` `{id, status, title, text, hired}` (ephemeral).

Bench: `python -m sabha.spbench --tasks all` runs ten graded tasks (NER, financial sentiment, prompt injection,
emotion, GSM8K, HumanEval, English->Hindi, CNN/DM summaries, LibriSpeech, IAM handwriting) twice, as a Specialists
job and as the deep model answering itself, and writes `<data>/specialists/bench/<stamp>/RESULTS.md`.

## 28. Unified fleet router, scoped worker join tokens & coordinator mode (`sabha/router.py`, `sabha/boxes.py`, `scripts/join.py`)

Every Sabha mode (Talk, Council, Work/`dsh`, Desk, Nirmana Flows, Specialists, Research, and external OpenAI clients)
pools across local GPUs and all linked Kaggle/Colab teammate boxes through the hub's OpenAI-compatible router:

| Method & path | Auth | Returns / Behavior |
|---|---|---|
| `GET /api/fleet/status` | master token | `{roles:{deep:{ready,total,conc,inflight,tps},...}, endpoints:[...], boxes_up, boxes_total, gpus_local, gpus_remote, gpus_total, total_conc, total_inflight}` |
| `GET /api/fleet/v1/models` | master or `agent_token` | OpenAI model list (`deep`, `reader`, `s1`, `auto`, plus ready model ids) |
| `POST /api/fleet/v1/chat/completions` | master or `agent_token` | Load-balances (biggest capacity -> least loaded -> local over remote), streams SSE upstream for remote boxes (preventing Cloudflare 100 s timeouts even for `stream:false`), and fails over automatically on 401/403/404/429/5xx/disconnect (60 s bench). |
| `GET /api/boxes/invite[?origin=&kind=&label=]` | master token | `{join_token, hub_base, join_url, repo, branch, one_liner, cell}`. Uses a scoped worker join token (`sjw_...`) that ONLY authorizes `POST /api/boxes/announce` (401 on all admin routes) — never exposes the master `SABHA_TOKEN`. |
| `POST /api/boxes/invite/rotate` | master token | Rotates `join_token` in `boxes.json` (existing linked boxes stay linked; old join cells stop working). |
| `POST /api/boxes/{id}/load`, `POST .../models/{role}/ctx`, `DELETE .../models/{role}`, `GET .../models/{role}/log`, `POST .../update` | master token | Hub-side orchestration proxies forwarding Nirmana/update actions to a linked box using its stored token. |
| `DELETE /api/specialists/{id}`, `GET /api/specialists/{id}/export[?token=]` | master token | Remove a finished/queued specialist job; download full `outputs.jsonl` (untruncated). |

Boot modes (`SABHA_MODE` / CLI flags):
- `hub` (default): full Sabha box with UI, agents, Drive, Desk, Research, and local GPU models.
- `worker` (`--worker`, auto-enabled when `SABHA_JOIN` is set): slim GPU-only node; `scripts/box_setup.sh --worker` skips Node 24, `dsh`, and Drive/Desk packages; serves `/api/relay` + remote orchestration and auto-announces to the team hub.
- `coordinator` (`--coordinator`, `SABHA_MODELS=0`): headless control plane needing zero local GPUs; auto-seeds the default 4-agent crew once the first worker box joins.
- Minimal 3-line bootstrap (`scripts/join.py`) and optional Kaggle Dataset fast-boot cache (`scripts/build_cache.sh`, `/kaggle/input/sabha-cache` or `SABHA_CACHE_DIR`).

## 29. Epistemic World Model — ADITI Core v1.0 / Shrishti (`sabha/worldmodel/`)

First-class scalar energy-based world model ingrained into Sabha: 3-band residual stream tap (`~40% / ~60% / ~78%` layers of a frozen Host LLM) -> SimNorm Logit-Space Causal JEPA Predictor -> 3-member Spectral-Normalized Energy Ensemble -> Zero-Shot OOD Epistemic Manifold Barrier (PCA-Mahalanobis + DAE) -> Conformal 3-Zone Safety Router (`FAST_GEODESIC`, `SYSTEM2_DELIBERATE`, `HARD_BLOCK_H1_PROBE`) + Titans-style Online Blindspot Sculpting with Functional Anchor Distillation.

| Method & path | Auth | Returns / Behavior |
|---|---|---|
| `GET /api/worldmodel` | master or `agent_token` | `{loaded, bundle_path, device, host_model, bands, thresholds, sculpt_events, benchmark_card, available_bundles, recent}` |
| `POST /api/worldmodel/load` | master token | `{path?, device?, host_model?, attach_tap?}` — loads `aditi_v1_prod_bundle.pt` + 3-band host tap onto the requested or freest GPU without blocking the event loop. |
| `POST /api/worldmodel/unload` | master token | Unloads world model & host tap and frees VRAM. |
| `POST /api/worldmodel/deliberate` | master or `agent_token` | `{goal, state?, candidates:[...], labels?}` -> ranks candidates by `E_prod = E_mean + beta * E_epistemic_std` and returns conformal `routing_zone`, `allowed_horizon` (`12`/`3`/`1`), `selected_idx`, per-candidate energy telemetry, and `latency_ms`. |
| `POST /api/worldmodel/sculpt` | master token | `{goal, state?, valid_action, bad_action, steps?, lr?, save?}` — Titans-style online fast-weight blindspot sculpting with L2 parameter anchor + Functional Anchor Distillation (`anchor_mean_drift`). |
| `POST /api/worldmodel/workflow` | master or `agent_token` | `{goal, state?, k=4, role="deep", task_type="code"\|"sql"\|"plan", temperature=0.7}` — samples `k` candidates in parallel via Sabha's `/api/fleet/v1` router (e.g. `Qwen3.5-9B` on GPU 0) and gates/ranks them via the loaded world model (e.g. GPU 1). |

Training & zero-leak evaluation CLI: `python -m sabha.worldmodel.train --out <data>/worldmodel --device cuda:1`. Events: `worldmodel.loaded`, `worldmodel.unloaded`, `worldmodel.decision`, `worldmodel.sculpted`.


## 30. Team: a lead agent runs a team while the owner is away (`sabha/team.py`, `sabha/teamtools.py`)

The owner gives a goal, a time budget and the seats it lends. The lead (a Work mission, crew Lead by default) sees the
GPUs, chooses and loads the models the work needs, sends tasks to other agents, is woken with their results, and
writes REPORT.md. When it finishes, the team **returns by itself**: models its agents added leave, lent seats are put
back exactly as they were (the `layout.json` server entries saved at start), the owner gets a `run_done` alert and a
Talk card. State: `<data>/team/teams.json`. All team missions share the folder `<data>/team/<id>/`.

| Route | Token | Body / result |
|---|---|---|
| `POST /api/team` | owner | `{goal, hours=2 (0.05..12), lend:[role...], agent="Lead", title?, thread_id?}` -> team. The lead's own seat cannot be lent. |
| `GET /api/team`, `GET /api/team/{id}` | owner | teams with `status` working\|returning\|returned, `members[]` (live mission status + result start), `log[]`, `report`, `returned {removed, restored, why}` |
| `POST /api/team/{id}/stop` | owner | call the team back now: stop every mission, return. |
| `GET /api/team/agent/gpus?mission=` | agent | per GPU: `total_gb`, `free_gb` (real, from telemetry), `layout_share_free`, `seats[] {role, label, hf, ctx, status, lent, added_by_agent}` |
| `POST /api/team/agent/fit` | agent | `{mission, hf, ctx?}` -> per GPU option `{gpus, fits, ctx_fit, why}` (layout AND real free memory) |
| `POST /api/team/agent/free` | agent (lead) | `{mission, role}`: a LENT seat only; removes its server and waits (<=120 s) until its memory is really free |
| `team load OWNER/NAME` (CLI) | agent (lead) | `POST /api/provision {hf, kind: llm, mission}` + polls until ready; prints the SEAT name (m3, ...) for `--model` |
| `POST /api/team/agent/send` | agent (lead) | `{mission, agent, task, model?: role, title?}` -> worker mission on that seat's model (`mission.model_id`); at most 6 running, 24 in all |
| `GET /api/team/agent/status?mission=` | agent | members with status, seconds, result start; `left_s` to the deadline |
| `POST /api/team/agent/result` | agent | `{mission, id or n}` -> whole result text; marks it delivered when the lead reads a finished one |
| `POST /api/team/agent/stop` | agent (lead) | `{mission, id or n}` |

The loop: a worker or the lead ends a run -> `missions._card_on_end` -> `Team.mission_ended` -> when every worker has
finished, results the lead has not seen go to it as ONE mission note (it resumes on the same session; MAX_WAKES 16).
When the lead has finished, no worker is running and every result was delivered -> return. A watchdog (20 s) handles
the deadline (stop workers, one "TIME IS UP" note to the lead; GRACE 20 min later stop the lead and return) and teams
whose missions a hub restart stopped. Models are tied to a team through the provision record's `mission` (the
`models add` command sends `SABHA_MISSION`). Events: `team.updated {team}`. Test: `python3 tests/test_team.py`.


## 31. Personal: Sabha as the owner's personal agent (`sabha/personal/`)

Skeleton. One agent (crew Lead by default, `personal.json agent`) with the owner's channels as tools. The ten tools are in
EVERY Talk thread (`talk.py` adds `PERSONAL_TOOLS`, the system prompt gets `Personal.rules()`: owner, local time, what is
connected). Telegram messages that are not /commands, and voice notes, go to the "Personal" Talk thread
(`Personal.chat`); a voice note is transcribed (voice server Whisper) and answered with text plus a voice note (Kokoro WAV ->
ffmpeg opus -> sendVoice).

| Tool | Does | Waits for approval |
|---|---|---|
| `check_email {query?, unread_only?, limit?}` / `read_email {id}` | IMAP on the Notifications email account (BODY.PEEK: stays unread). Gmail search syntax on Gmail | no |
| `send_email {to[], subject, body, reply_to_id?}` | SMTP; names resolve through contacts | when any recipient is not the owner |
| `agenda {days?, start?}` | the private iCal address; DAILY/WEEKLY (BYDAY, INTERVAL, COUNT, UNTIL) expanded, EXDATE skipped | no |
| `add_event {title, start, minutes?, location?, notes?, invite[]?}` | an emailed METHOD:REQUEST invitation (Google adds it to the calendar) | when it invites anyone else |
| `call_phone {to?, message?, converse?, purpose?}` | Twilio. Audio is the agent's Kokoro voice at `/hook/audio/<random>.wav` (else Twilio `<Say>`). converse: `<Gather input="speech">` -> `POST /hook/twilio/{cid}/turn` -> agent reply (no thinking, <=220 tokens) -> next turn; >9 s answers are bridged with `/wait`; `[END]`, a short "bye" or 12 turns end it; transcript to the origin Talk thread | when `to` is not the owner |
| `message_me {text, via?, voice?}` | telegram (default, `voice` adds a voice note), ntfy, whatsapp, email, call (Twilio or the CallMeBot Telegram call) | no |
| `contacts {query?}` / `save_contact {name, email?, phone?, notes?}` | `personal.json contacts[]` | no |
| `approvals {}` | pending and recent approvals | no |

Approvals: `<data>/personal/approvals.json`; each ask goes to Telegram (`/approve ID`, `/deny ID`, `/pending`) and to every
channel at level important (kind `approval`, never a call). After a decision the origin Talk thread gets a system line.
Everything is logged in `<data>/personal/audit.jsonl`.

| Route | Token | |
|---|---|---|
| `GET /api/personal` | owner | settings (secret fields "(set)"), owner, `connectors {email, calendar, phone, telegram, telegram_call, voice: {ok, how}}`, approvals, calls, tools |
| `PUT /api/personal` | owner | `{owner {name, email, phone, tz}, calendar {ics_url}, mail {imap_host, imap_port}, voice {voice, lang}, agent, contacts}` |
| `POST /api/personal/approvals/{id}` | owner | `{decision: approve\|deny}` -> runs it; status done\|failed\|denied with `result` |
| `POST /api/personal/chat` | owner | `{text, voice?}` -> `{reply}` (the Personal thread) |
| `POST /api/personal/tool` | owner | `{name, args}` -> `{text, step}` (testing) |
| `POST /hook/twilio/{cid}/{turn\|wait\|status}` | none: X-Twilio-Signature over the public URL | TwiML |
| `GET /hook/audio/{name}` | none: unguessable name | the agent's voice clip |

Secrets (box.py `PERSONAL_SECRETS` -> `<data>/personal/personal.json`): CALENDAR_ICS_URL, IMAP_HOST, OWNER_NAME, OWNER_EMAIL,
OWNER_PHONE, OWNER_TZ (default Asia/Kolkata). Email, Twilio and Telegram use the Notifications secrets (SMTP_*, TWILIO_*,
TELEGRAM_*). Not yet: Google Calendar API (OAuth) for edits, a Telegram user-account call (a bot cannot call), the app panel.
Test: `python3 tests/test_personal.py` (nothing leaves the box).

## 32. Study: four guides read a paper with you (`sabha/study.py`, `web/js/study.js`)

The Council tab is now a learning tool. A learner gives a paper (arXiv id, link or pasted text) and four guides read it:

| guide | job | runs |
|---|---|---|
| **Atlas** | the big picture and a tour of what matters (6 to 8 stops, each on an exact sentence) | ahead, on `deep` |
| **Vernier** | the numbers: reads the paper in parts, keeps only numbers that appear in the paper, picks the 5 to 8 that show why it matters | ahead, on `reader` |
| **Lantern** | paragraph by paragraph: explains paragraph i when the learner steps to it, prepares the next two | on demand, on `reader` |
| **Horizon** | 3 arXiv searches, then new ideas, workarounds for the limits, newer papers to read | ahead, on `deep` |

REST: `GET /api/studies`, `POST /api/studies {source?, text?, question?, guides?}`, `GET /api/studies/{id}`,
`GET /api/studies/{id}/paper` -> `{sections: [{title, first}], paras: [{i, sec, kind: p|h, text}]}`,
`POST /api/studies/{id}/explain {i}` -> `{i, text}`, `POST /api/studies/{id}/ask {guide, question, i?, stop?}` -> `{answer}`,
`POST /api/studies/{id}/guides/{atlas|vernier|horizon}/run`, `POST /api/studies/{id}/stop`, `DELETE /api/studies/{id}`.

A study: `{id, title, source, question, status: fetching|ready|failed, error, paper: {title, authors, url, abstract,
n_paras, n_words, n_sections}, guides: {<g>: {state: waiting|working|done|failed|stopped|off|ready, note, error, tour, extra}}}`.
A tour stop: `{kind: text|value|idea|list|fixes|papers, title, say?, at?: {i, s, e}, ...}`; `at` = paragraph i, characters
s..e, so the app highlights the exact sentence. No events: the app polls `GET /api/studies/{id}` every 2 s while a guide
works. Model calls are recorded under exchanges scope `study`. Files: `<data>/studies/<id>/{study.json, paper.json, explains.json}`.
The old council API is still served; the tab no longer shows it. Work is out of the tab bar for now.

## 33. Code Codex from GitHub, code-proven links, Ask the map

**Open a repository.** `POST /api/codex/repo/scan {url}` takes `owner/repo`, a repo link, a `/tree/<ref>/<dir>` link
(lists only that folder) or a `/blob/<ref>/<file>` link (pre-picks that file for line by line). The box makes a
shallow clone that leaves out files over 400 KB (`--depth 1 --filter=blob:limit=400k --no-checkout`), lists it with
`ls-tree` and reads sizes from the local objects. No GitHub API quota is used. (A fully blobless clone is a trap:
asking it for sizes downloads every file one request at a time.) If git fails, the REST tree API is used. A private
repo uses the token saved in the profile, only after the anonymous attempt fails, and only through git's
environment. The answer: `{id, owner, repo, ref, sha, prefix, files: [{path, size, lang, kind, est_lines, ok, why}],
suggested, suggested_lines, readme, truncated, method, seconds}`. `kind` is source / test / notebook / config /
docs / vendor / binary / other. Files that are binary, over 400 KB or empty have `ok: false`. Listings are cached
for 30 minutes.

**Analyse the picked files.** `POST /api/codex {repo: {scan_id, files: [{path, mode: "map" | "lines"}]}, seats}`.
The limits are 300 files, 60,000 lines in all and 12,000 lines set to `lines`. Each file becomes a cell with `path`
and `explain`. A notebook in the repo becomes one cell per code cell. `doc.repo` keeps the owner, ref, sha and the
per-file mode. Vyakhya explains only the `explain` cells. Rachana maps them all, and reads repo files side by side
(4 at a time, each with its own forward state). Block ids are renumbered in reading order after Pass 1.

**Model seats.** `seats = {line_explainer, architect}`, each `auto | deep | reader`. With `auto`, each agent starts
on its own model (Vyakhya on reader, Rachana on deep) and borrows the other model when its own has no free slot.
Each model has 6 slots, shared by all jobs. A pinned seat never borrows. With one model loaded, both seats share
it. If models are still loading, Codex waits. If no model is loaded at all, the job fails with a plain message.
`agents.*.used` counts calls per model.

**Links the code proves.** After Pass 1, `codex_links.code_relations` reads definitions and uses with regular
expressions (Python, JS/TS, Go, Rust, C/C++/CUDA, Java/Kotlin, Ruby, PHP, Verilog, and a generic fallback):
- A call is `invokes` (from the caller to the callee).
- An UPPER_CASE constant that is read is `configures` (from the definer to the reader).
- Any other use is `reuses`.

A name only counts if one or two blocks define it, it is not a common word, and it appears as a whole identifier
outside comments and strings. These links feed Pass 2 as facts. They are merged at the end. Every relation has
`src`: `code`, `model`, or `both` when the model named the same pair. `file_links` lists imports between picked
files. When there are more than 90 blocks, Pass 2 groups files into systems from a per-file digest, then relates
each system's blocks in one call per system.

**Ask the map.** `POST /api/codex/{id}/find {q}` scores every block against the question's words, expanded with
synonyms (gpu → cuda, device, nvidia…). It sends the top candidates (id, file, title, purpose, identifiers from
the code) to the deep model, which picks 1 to 6. The answer: `{q, answer, hits: [{id, why, title, where,
system}], via: "model" | "words"}`. Without a model, the word matches are the answer.

**More.** `POST /api/codex/{id}/explain {cells: [index]}` sets those cells to line by line and explains them in
the background. `POST /api/codex/{id}/remap` redoes Pass 2 and 3 and the code links over the blocks already found
(line explanations stay).
