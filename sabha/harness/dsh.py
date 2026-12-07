"""DeepSeek Harness (`dsh`) adapter.

Runs `dsh --profile headless --patch <run_dir>/patch.yml --json [--session-id ID] -`
in the mission workspace, writes the task to stdin and closes it, then maps
each NDJSON stdout line to a run event:

    session     -> run.started        status      -> run.status
    thinking    -> run.thinking       text        -> run.text
    tool_call   -> run.tool_call      tool_result -> run.tool_result
    final       -> run.final          error       -> run.error
    anything else -> run.raw          stderr lines -> run.stderr

Extra fields (for example `truncated`) are passed through in `data`.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

from ..util import group_kwargs, kill_tree, read_lines
from .base import Harness, RunContext

log = logging.getLogger("sabha.dsh")

DSH_MISSING = ("dsh not found on PATH; it needs Node >= 24.9 and a pinned version "
               "(pre-releases only): npm i -g @deepseek-ai/dsh@0.2.1-rc.5")


# dsh's own web_search needs a paid search key (DeepSeek, Exa or Perplexity). Without one it
# fails on every call and small models burn their steps retrying it. So the hub puts three
# key-free commands on PATH (sabha/webtools.py) and tells the agent about them up front.
WEB_NOTE = (
    "Box note: you have internet access through three shell commands. Run them with your shell tool.\n"
    "  websearch \"query\"                        web search: titles, links, snippets\n"
    "  papers \"query\" [--new]                   arXiv search: titles, authors, dates, abstracts\n"
    "  webread URL [--offset N] [--find WORD]   read a page or a PDF as text, 6000 characters at a time\n"
    "Do not call the built-in web_search tool: it has no API key here and always fails. "
    "Your context is small, so read one page at a time and write down what you need before the next one.\n"
    "If the work needs a model you do not have (sentiment of text columns, embeddings to match records, named "
    "entities, OCR, another language model), use the models command: models find WORDS, models add OWNER/NAME "
    "(the hub tests it first), models run / models ask. Run models --help for details."
)
TOOLS = {"websearch": ("webtools", "search"), "papers": ("webtools", "papers"), "webread": ("webtools", "read"),
         # the drive: tables and documents the person uploaded (sabha/desktools.py)
         "data": ("desktools", "data"), "sql": ("desktools", "sql"), "docs": ("desktools", "docs"),
         "finding": ("desktools", "finding"),
         # models the work needs, each tested by the hub before use (sabha/modeltools.py, sabha/provision.py)
         "models": ("modeltools", ""),
         # a lead agent runs a team while the owner is away (sabha/teamtools.py, sabha/team.py)
         "team": ("teamtools", "")}


def install_tools(data_dir: Path) -> Path:
    """Write the websearch / papers / webread wrappers into <data>/bin and return that folder."""
    bin_dir = Path(data_dir) / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    pkg_root = Path(__file__).resolve().parents[2]
    for name, (mod, sub) in TOOLS.items():
        if os.name == "nt":
            (bin_dir / f"{name}.cmd").write_text(
                f'@echo off\nset "PYTHONPATH={pkg_root}"\n"{sys.executable}" -m sabha.{mod} {sub} %*\n',
                encoding="utf-8", newline="\r\n")
        else:
            path = bin_dir / name
            path.write_text(f'#!/bin/sh\nPYTHONPATH="{pkg_root}" exec "{sys.executable}" -m sabha.{mod} {sub} "$@"\n',
                            encoding="utf-8", newline="\n")
            path.chmod(0o755)
    return bin_dir


def dsh_path() -> str | None:
    """The dsh executable (dsh.cmd on Windows), or None."""
    return shutil.which("dsh")


def make_patch(model: dict) -> str:
    """patch.yml for one run. Written by hand; JSON strings are valid YAML scalars."""
    q = json.dumps
    served = model.get("served_name") or model.get("name") or "model"
    window = int(model.get("context_window") or 32768)
    # Compaction (dsh-compaction-basic) defaults are sized for very large windows: headroomTokens 65536 leaves a
    # 32k model a NEGATIVE pressure threshold, so it never compacted and long Work runs died 'max-tokens' with the
    # session full (seen: 26.8k of 32k, a 1-token reply). Scale everything to this model's window instead.
    reply = min(8192, window // 4)  # a whole file in one write needs room: 4096 cut a 9B mid-file (fatal max-tokens at 14.9k)
    headroom = max(1024, window // 16)
    return (
        "- id: llm-pi-ai\n"
        "  config:\n"
        "    providers:\n"
        "      sabha:\n"
        "        displayName: Sabha\n"
        "        apiKeyEnv: SABHA_LLM_KEY\n"
        "        api: openai-completions\n"
        f"        baseURL: {q(model.get('base_url') or '')}\n"
        "        models:\n"
        f"          - id: {q(served)}\n"
        f"            contextWindow: {window}\n"
        f"            maxTokens: {reply}\n"
        "- id: agent-default-model\n"
        "  config:\n"
        "    provider: sabha\n"
        f"    model: {q(served)}\n"
        "- id: compaction-basic\n"
        "  config:\n"
        "    thresholdRatio: 0.7\n"
        f"    headroomTokens: {headroom}\n"
        "    retainRatio: 0.2\n"
        f"    maxTokens: {min(2048, reply)}\n"
    )


def _rename(d: dict, old: str, new: str) -> None:
    if old in d:
        d[new] = d.pop(old)


class _Mapper:
    """Turns dsh stdout lines into protocol run events."""

    def __init__(self, ctx: RunContext):
        self.ctx = ctx

    def on_line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            ev = json.loads(text)
        except ValueError:
            self.ctx.emit("run.raw", {"raw": text})
            return
        if not isinstance(ev, dict):
            self.ctx.emit("run.raw", {"raw": ev})
            return
        kind = ev.get("type")
        rest = {k: v for k, v in ev.items() if k != "type"}
        _rename(rest, "sessionId", "session_id")
        _rename(rest, "callId", "call_id")
        ctx = self.ctx
        if kind == "session":
            data = {
                "run": ctx.run,
                "harness": "dsh",
                "model_id": (ctx.model or {}).get("id", ""),
                "session_id": rest.pop("session_id", "") or "",
                "cwd": rest.pop("cwd", ctx.cwd),
                "resumed": ctx.resumed,
            }
            data.update(rest)
            ctx.emit("run.started", data)
        elif kind == "status":
            ctx.emit("run.status", rest)
        elif kind in ("thinking", "text"):
            ctx.emit(f"run.{kind}", rest)
        elif kind == "tool_call":
            data = {"call_id": rest.pop("call_id", ""), "tool": rest.pop("tool", ""),
                    "input": rest.pop("input", {})}
            data.update(rest)
            ctx.emit("run.tool_call", data)
        elif kind == "tool_result":
            data = {"call_id": rest.pop("call_id", ""), "status": rest.pop("status", "completed"),
                    "result": rest.pop("result", None)}
            data.update(rest)
            ctx.emit("run.tool_result", data)
        elif kind == "final":
            data = {"text": rest.pop("text", "") or "", "reason": rest.pop("reason", None)}
            data.update(rest)
            ctx.emit("run.final", data)
        elif kind == "error":
            data = {"message": str(rest.pop("message", "") or "error")}
            data.update(rest)
            ctx.emit("run.error", data)
        else:
            ctx.emit("run.raw", {"raw": ev})


class DshHarness(Harness):
    name = "dsh"

    async def run(self, ctx: RunContext) -> None:
        exe = dsh_path()
        if not exe:
            ctx.emit("run.error", {"message": DSH_MISSING})
            ctx.exit_code = 127
            return
        model = ctx.model
        if not model or model.get("kind") == "mock" or not model.get("base_url"):
            name = (model or {}).get("name", "none")
            ctx.emit("run.error", {"message": (
                f"dsh needs a model with an OpenAI-compatible base_url; this agent's model is "
                f"{name!r}. Pick a served model, or switch the agent to the mock harness.")})
            ctx.exit_code = 2
            return

        mission_id = ctx.mission["id"]
        run_dir = Path(ctx.data_dir) / "runs" / f"{mission_id}-r{ctx.run}"
        run_dir.mkdir(parents=True, exist_ok=True)
        patch = run_dir / "patch.yml"
        patch.write_text(make_patch(model), encoding="utf-8")
        home = Path(ctx.data_dir) / "dsh_home" / ctx.agent.get("id", "agent")
        home.mkdir(parents=True, exist_ok=True)

        env = dict(os.environ)
        # Scrub hub/owner secrets from the agent shell (dsh runs with danger-full-access).
        # Keep only search keys (websearch needs them), SABHA_AGENT_TOKEN (/api/provision), and SABHA_LLM_KEY.
        key_env = model.get("api_key_env") or ""
        llm_key = (os.environ.get(key_env, "") if key_env else "") or "none"
        for k in list(env):
            if k in ("SABHA_TOKEN", "HF_TOKEN", "HUGGING_FACE_HUB_TOKEN", "SABHA_GIT_TOKEN", "GITHUB_TOKEN",
                     "TELEGRAM_BOT_TOKEN", "TWILIO_SID", "TWILIO_TOKEN", "SMTP_PASSWORD", "CALLMEBOT_KEY",
                     "NGROK_AUTHTOKEN", "NTFY_TOPIC", "SABHA_JOIN") or k.startswith("SABHA_BOX_KEY_"):
                env.pop(k, None)
        env["PATH"] = str(install_tools(Path(ctx.data_dir))) + os.pathsep + env.get("PATH", "")
        env.update({
            "DSH_HOME": str(home),
            "DSH_PERMISSION_MODE": "danger-full-access",
            "SABHA_LLM_KEY": llm_key,
            "SABHA_DRIVE": str(Path(ctx.data_dir) / "drive"),
            "SABHA_MISSION": str(mission_id),
            "SABHA_AGENT_NAME": str(ctx.agent.get("name") or "agent"),
        })
        env.update({str(k): str(v) for k, v in (ctx.mission.get("env") or {}).items()})  # desk jobs: job folder, task id
        args = [exe, "--profile", "headless", "--patch", str(patch), "--json"]
        if ctx.session_id:
            args += ["--session-id", ctx.session_id]
        args.append("-")

        task = ctx.task
        persona = (ctx.agent.get("persona") or "").strip()
        if not ctx.session_id:
            task = f"{WEB_NOTE}\n\n{task}"
            if persona:
                task = f"{persona}\n\n---\n\n{task}"

        try:
            proc = await asyncio.create_subprocess_exec(
                *args,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                cwd=ctx.cwd, env=env, **group_kwargs(),
            )
        except OSError as e:
            ctx.emit("run.error", {"message": f"could not start dsh: {e}"})
            ctx.exit_code = 126
            return

        mapper = _Mapper(ctx)

        def on_stderr(line: str) -> None:
            if line.strip():
                ctx.emit("run.stderr", {"line": line.rstrip()})

        readers = {
            asyncio.create_task(read_lines(proc.stdout, mapper.on_line)),
            asyncio.create_task(read_lines(proc.stderr, on_stderr)),
        }
        try:
            proc.stdin.write(task.encode("utf-8"))
            await proc.stdin.drain()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            try:
                proc.stdin.close()
            except OSError:
                pass

        waiter = asyncio.create_task(proc.wait())
        stopper = asyncio.create_task(ctx.stop_event.wait())
        try:
            done, _ = await asyncio.wait({waiter, stopper}, return_when=asyncio.FIRST_COMPLETED)
            if waiter not in done:
                await kill_tree(proc)  # stop: kill the whole tree, then await exit
            await waiter
        finally:
            stopper.cancel()
            if proc.returncode is None:
                await kill_tree(proc)
            _, pending = await asyncio.wait(readers, timeout=5)
            for t in pending:
                t.cancel()
        ctx.exit_code = proc.returncode
