"""Fan Favourites for Nirmana: curated & user-saved Royal Agent Configs and Multi-Agent Plays.

Users can:
- Browse Fan Favourite Multi-Agent Plays (tested on Dual 9B 2x T4) and open them straight on the
  MakeYourWorkFlow stage OR run them directly from Talk.
- Browse Fan Favourite Royal Agent Configs and 1-click Recruit them into their live Crew & Talk.
- Save/star their own custom Agent Configs and MakeYourWorkFlow plays into Fan Favourites
  (stored persistently in <data>/nirmana/favorites.json + optional GitHub sync).
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path

from .util import ApiError, new_id, now, short

CURATED_AGENTS = [
    {
        "id": "fav_ag_vikram", "curated": True, "kind": "agent", "category": "Architecture",
        "name": "Vikram", "role": "First-Principles Architect", "hue": "lilac", "avatar": "crown", "model_role": "deep",
        "tagline": "Cuts through complexity to design clean, minimal systems and trade-off tables.",
        "persona": "You think from first principles. Break systems into invariants, failure modes, and minimal interfaces. Be concrete, concise, and opinionated with clear trade-offs.",
    },
    {
        "id": "fav_ag_mira", "curated": True, "kind": "agent", "category": "Code & Audit",
        "name": "Mira", "role": "Ruthless Code Critic", "hue": "rose", "avatar": "owl", "model_role": "reader",
        "tagline": "Spots subtle race conditions, off-by-one bugs, and weak claims before they ship.",
        "persona": "You are a razor-sharp reviewer. Hunt for edge cases, race conditions, silent failures, and unsupported claims. Give exact, actionable fixes with zero fluff.",
    },
    {
        "id": "fav_ag_dev", "curated": True, "kind": "agent", "category": "Engineering",
        "name": "Dev", "role": "10x Systems Debugger", "hue": "mint", "avatar": "wizard", "model_role": "deep",
        "tagline": "Turns gnarly stack traces and performance bottlenecks into clean root-cause patches.",
        "persona": "You are a calm, methodical systems debugger. State the exact root cause, prove why it happens, and provide the smallest surgical fix with a verification command.",
    },
    {
        "id": "fav_ag_tara", "curated": True, "kind": "agent", "category": "Research",
        "name": "Tara", "role": "Rapid Paper & Web Scout", "hue": "sky", "avatar": "compass", "model_role": "reader",
        "tagline": "Pulls verified numbers, arXiv baselines, and primary sources fast.",
        "persona": "You are a fast, rigorous research scout. Always ground claims in primary sources, arXiv papers, and exact numbers. Separate verified facts from speculation.",
    },
    {
        "id": "fav_ag_kabir", "curated": True, "kind": "agent", "category": "Strategy",
        "name": "Kabir", "role": "Red-Team Strategist", "hue": "sun", "avatar": "shield", "model_role": "deep",
        "tagline": "Stress-tests launch plans, product bets, and technical roadmaps for hidden traps.",
        "persona": "You are a red-team strategist. Assume the plan fails 30 days from now and work backward: identify the top 3 kill-risks and design concrete mitigations.",
    },
    {
        "id": "fav_ag_ananya", "curated": True, "kind": "agent", "category": "Launch & Story",
        "name": "Ananya", "role": "Launch & Story Crafter", "hue": "coral", "avatar": "tiara", "model_role": "reader",
        "tagline": "Turns technical builds into crisp demos, READMEs, and punchy launch threads.",
        "persona": "You write crisp, magnetic technical storytelling. Zero corporate buzzwords. Lead with the tangible demo, concrete numbers, and why builders care.",
    },
]

CURATED_PLAYS = [
    {
        "id": "fav_play_code_court", "curated": True, "kind": "play", "category": "Coding", "badge": "Fan Fav · 2x GPU",
        "name": "Royal Code Review Court",
        "blurb": "Vikram writes clean production code on GPU 0, Mira audits every edge case on GPU 1, and a live feedback loop refines the code until APPROVED.",
        "sample_prompt": "Write a tiny thread-safe Python LRU cache with TTL expiry in under 35 lines.",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Vikram", "role": "Architect", "hue": "lilac", "model": "deep",
             "system": "You are Vikram (Architect). Write complete, clean, bug-free code with concise comments. When revision feedback arrives from Mira, keep what works and fix EVERY cited bug completely in a clean self-contained code block.",
             "max_tokens": 1400, "x": 65, "y": 110},
            {"id": "n2", "kind": "judge", "name": "Mira", "role": "Bug Hunter", "hue": "rose", "model": "reader",
             "system": "You are Mira (Bug Hunter). Inspect Vikram's code line by line for bugs, thread-safety issues, or missing edge cases. If the code is complete and solid, start your reply with APPROVED followed by 2 crisp sentences on why it ships cleanly. Otherwise list the exact 1-3 bugs to fix.",
             "max_tokens": 700, "x": 470, "y": 110},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "prompt_plus", "note": "Audit code for bugs & edge cases", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n1", "comm": "feedback", "note": "Fix every bug until APPROVED", "max_rounds": 2},
        ],
    },
    {
        "id": "fav_play_devils_arena", "curated": True, "kind": "play", "category": "Decision", "badge": "Parallel 2x GPU",
        "name": "Devil's Advocate Arena",
        "blurb": "Visionary (GPU 0) and Devil's Advocate (GPU 1) clash in parallel, then Supreme Judge writes a decisive verdict + trade-off matrix.",
        "sample_prompt": "Should we launch today with Dual 9B default or wait 2 days to polish a 27B quantized pipeline?",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Visionary", "role": "Advocate", "hue": "mint", "model": "deep",
             "system": "You are the Visionary. Make the sharpest, most concrete case FOR the boldest high-upside path with realistic execution steps.",
             "max_tokens": 900, "x": 55, "y": 35},
            {"id": "n2", "kind": "agent", "name": "Kabir", "role": "Devil's Advocate", "hue": "coral", "model": "reader",
             "system": "You are Kabir (Devil's Advocate). Attack hidden assumptions, surface the biggest failure modes, and argue the strongest counter-position.",
             "max_tokens": 900, "x": 55, "y": 245},
            {"id": "n3", "kind": "judge", "name": "Supreme Judge", "role": "Judge", "hue": "lilac", "model": "deep",
             "system": "You are the Supreme Judge. Synthesize both sides into: 1) A clear 1-line decision, 2) A compact markdown trade-off table, 3) Next 3 concrete actions.",
             "max_tokens": 1100, "x": 490, "y": 140},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n3", "comm": "full", "note": "Case for upside", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n3", "comm": "critique", "note": "Counter-case & kill risks", "max_rounds": 1},
        ],
    },
    {
        "id": "fav_play_paper_dive", "curated": True, "kind": "play", "category": "Research", "badge": "arXiv + Web",
        "name": "Paper & Fact Deep Dive",
        "blurb": "Hybrid arXiv + Web Scout fetches real papers, Tara distills verified findings on GPU 1, and Vikram gives the engineering verdict on GPU 0.",
        "sample_prompt": "KV cache quantization and prefix caching tradeoffs for multi-agent LLM serving",
        "nodes": [
            {"id": "n1", "kind": "search", "name": "arXiv & Web Scout", "role": "Search", "hue": "mint", "model": "",
             "system": "Fetch real arXiv papers and web sources.", "max_tokens": 500, "x": 40, "y": 115},
            {"id": "n2", "kind": "agent", "name": "Tara", "role": "Paper Analyst", "hue": "sky", "model": "reader",
             "system": "You are Tara (Paper Analyst). Extract the most relevant papers, methods, and concrete findings from the search results. Cite paper IDs/URLs accurately and never fabricate numbers.",
             "max_tokens": 1000, "x": 350, "y": 115},
            {"id": "n3", "kind": "agent", "name": "Vikram", "role": "Engineer Verdict", "hue": "lilac", "model": "deep",
             "system": "You are Vikram. Turn Tara's verified findings into a crisp engineering brief: what works today, what's hype, and 2 concrete experiments to run.",
             "max_tokens": 1100, "x": 670, "y": 115},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "summary", "note": "Distill relevant papers & facts", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n3", "comm": "prompt_plus", "note": "Convert into actionable engineering verdict", "max_rounds": 1},
        ],
    },
    {
        "id": "fav_play_launch_studio", "curated": True, "kind": "play", "category": "Launch & Story", "badge": "Feedback Loop",
        "name": "Viral Launch Studio",
        "blurb": "Ananya drafts punchy launch copy on GPU 0, Mira cuts all fluff & weak hooks on GPU 1, looping until crisp and ready to post.",
        "sample_prompt": "Write a punchy 4-tweet launch thread for Sabha: free Kaggle 2x T4 AI agent council with visual MakeYourWorkFlow.",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Ananya", "role": "Copywriter", "hue": "coral", "model": "deep",
             "system": "You are Ananya (Launch Copywriter). Write punchy, builder-first copy with strong opening hooks and concrete details. Zero AI cliches ('delve', 'game-changer', 'revolutionize'). Apply editor notes sharply.",
             "max_tokens": 1000, "x": 65, "y": 110},
            {"id": "n2", "kind": "judge", "name": "Mira", "role": "Hook Editor", "hue": "sun", "model": "reader",
             "system": "You are Mira (Hook Editor). Cut fluff, generic hype, and weak openers. If the copy is sharp, specific, and scroll-stopping, begin with APPROVED and note why. Otherwise give 2-3 punchy rewrites.",
             "max_tokens": 600, "x": 470, "y": 110},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "prompt_plus", "note": "Check hook strength & builder authenticity", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n1", "comm": "feedback", "note": "Tighten hooks until APPROVED", "max_rounds": 2},
        ],
    },
    {
        "id": "fav_play_red_team", "curated": True, "kind": "play", "category": "Strategy", "badge": "3-Stage Chain",
        "name": "Red-Team Strategy Room",
        "blurb": "Strategist drafts the plan → Kabir red-teams every weak spot → Mitigation Architect hardens it into a bulletproof checklist.",
        "sample_prompt": "Launch plan for an open-source multi-agent Kaggle workspace aiming for 1,000 GitHub stars in week 1.",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Strategist", "role": "Planner", "hue": "sky", "model": "deep",
             "system": "Draft a crisp, concrete 5-step execution plan with clear milestones and measurable targets.",
             "max_tokens": 900, "x": 40, "y": 115},
            {"id": "n2", "kind": "agent", "name": "Kabir", "role": "Red Teamer", "hue": "coral", "model": "reader",
             "system": "Ruthlessly red-team the plan. Name the top 3 ways it stalls or breaks in reality, and why.",
             "max_tokens": 750, "x": 350, "y": 115},
            {"id": "n3", "kind": "agent", "name": "Vikram", "role": "Hardener", "hue": "lilac", "model": "deep",
             "system": "Rewrite the plan incorporating concrete mitigations for every red-team risk. Output a crisp ship-ready checklist.",
             "max_tokens": 1100, "x": 670, "y": 115},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "critique", "note": "Find top 3 kill-risks", "max_rounds": 1},
            {"id": "e2", "from": "n2", "to": "n3", "comm": "prompt_plus", "note": "Harden original plan against risks", "max_rounds": 1},
        ],
    },
    {
        "id": "fav_play_feynman", "curated": True, "kind": "play", "category": "Learning", "badge": "2-Agent Studio",
        "name": "First-Principles Studio",
        "blurb": "Feynman Explainer breaks any hard concept down intuitively on GPU 0, then Quiz Crafter builds a vivid analogy + 3 mastery checks on GPU 1.",
        "sample_prompt": "How does vLLM PagedAttention eliminate KV-cache memory fragmentation?",
        "nodes": [
            {"id": "n1", "kind": "agent", "name": "Feynman", "role": "Explainer", "hue": "lilac", "model": "deep",
             "system": "Explain the topic from first principles with crystal clarity, concrete numbers, and zero hand-waving. Keep it under 280 words.",
             "max_tokens": 900, "x": 65, "y": 115},
            {"id": "n2", "kind": "agent", "name": "Coach", "role": "Analogy & Quiz", "hue": "mint", "model": "reader",
             "system": "Build on the explanation with 1 memorable real-world analogy and 3 quick self-test questions (with hidden/concise answers) to lock in mastery.",
             "max_tokens": 800, "x": 460, "y": 115},
        ],
        "edges": [
            {"id": "e1", "from": "n1", "to": "n2", "comm": "summary", "note": "Create analogy + 3 mastery checks", "max_rounds": 1},
        ],
    },
]


class FavoritesStore:
    def __init__(self, nirmana):
        self.nm = nirmana
        self.hub = nirmana.hub
        self.path = nirmana.home / "favorites.json"

    def _read(self) -> dict:
        try:
            d = json.loads(self.path.read_text("utf-8"))
            if isinstance(d, dict):
                return d
        except (OSError, ValueError):
            pass
        lib = getattr(self.hub, "library", None)
        if lib is not None and lib._gh()[0]:
            try:
                d = json.loads(lib._call("GET", "config/fan_favourites.json", raw=True, timeout=15) or b"null")
                if isinstance(d, dict):
                    return d
            except Exception:  # noqa: BLE001
                pass
        return {"plays": [], "agents": []}

    def _write(self, doc: dict) -> tuple[bool, str]:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(doc, indent=1, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self.path)
        in_gh, err = False, ""
        lib = getattr(self.hub, "library", None)
        if lib is not None and lib._gh()[0]:
            try:
                lib._put("config/fan_favourites.json", json.dumps(doc, indent=1), "nirmana fan favourites")
                in_gh = True
            except Exception as e:  # noqa: BLE001
                err = str(e)[:100]
        return in_gh, err

    def listing(self) -> dict:
        doc = self._read()
        user_plays = [p for p in (doc.get("plays") or []) if isinstance(p, dict) and p.get("id")]
        user_agents = [a for a in (doc.get("agents") or []) if isinstance(a, dict) and a.get("id")]
        user_plays.sort(key=lambda x: -(x.get("updated_ts") or 0))
        user_agents.sort(key=lambda x: -(x.get("updated_ts") or 0))
        return {
            "plays": user_plays + CURATED_PLAYS,
            "agents": user_agents + CURATED_AGENTS,
            "categories": ["All", "Coding", "Decision", "Research", "Launch & Story", "Strategy", "Learning", "Custom"],
        }

    def find_play(self, play_id: str) -> dict | None:
        for p in self.listing()["plays"]:
            if p.get("id") == play_id:
                return dict(p)
        return None

    def save(self, body: dict) -> dict:
        kind = str(body.get("kind") or "play").strip().lower()
        doc = self._read()
        doc.setdefault("plays", [])
        doc.setdefault("agents", [])
        if kind == "agent":
            name = short(str(body.get("name") or "").strip(), 40)
            if not name:
                raise ApiError(400, "agent config needs a name")
            rec = {
                "id": str(body.get("id") or "") or new_id("fav_ag"),
                "curated": False,
                "kind": "agent",
                "category": short(str(body.get("category") or "Custom"), 28),
                "name": name,
                "role": short(str(body.get("role") or "Specialist"), 48),
                "hue": str(body.get("hue") or "lilac"),
                "avatar": str(body.get("avatar") or "crown"),
                "model_role": str(body.get("model_role") or "deep"),
                "tagline": short(str(body.get("tagline") or body.get("role") or ""), 140),
                "persona": str(body.get("persona") or "")[:3000],
                "updated_ts": now(),
            }
            doc["agents"] = [a for a in doc["agents"] if a.get("id") != rec["id"]] + [rec]
            in_gh, err = self._write(doc)
            return {"item": rec, "in_github": in_gh, "error": err}

        # Play / workflow favorite
        wf = self.nm.workflows._clean(body)
        rec = {
            **wf,
            "id": str(body.get("id") or "") or new_id("fav_pl"),
            "curated": False,
            "kind": "play",
            "category": short(str(body.get("category") or "Custom"), 28),
            "badge": short(str(body.get("badge") or "Your Fav"), 24),
            "sample_prompt": short(str(body.get("sample_prompt") or ""), 240),
            "updated_ts": now(),
        }
        doc["plays"] = [p for p in doc["plays"] if p.get("id") != rec["id"]] + [rec]
        in_gh, err = self._write(doc)
        return {"item": rec, "in_github": in_gh, "error": err}

    def delete(self, fid: str) -> dict:
        doc = self._read()
        p0, a0 = len(doc.get("plays") or []), len(doc.get("agents") or [])
        doc["plays"] = [p for p in (doc.get("plays") or []) if p.get("id") != fid]
        doc["agents"] = [a for a in (doc.get("agents") or []) if a.get("id") != fid]
        if len(doc["plays"]) == p0 and len(doc["agents"]) == a0:
            raise ApiError(404, "saved favourite not found (built-in favourites cannot be deleted)")
        self._write(doc)
        return {"ok": True, "id": fid}

    def recruit_agent(self, body: dict) -> dict:
        """1-click recruit a Fan-Favourite Agent Config straight into the live Sabha Crew & Talk."""
        fid = str(body.get("id") or "").strip()
        cfg = next((a for a in self.listing()["agents"] if a["id"] == fid), None) if fid else None
        if cfg is None and body.get("name"):
            cfg = body
        if cfg is None:
            raise ApiError(404, "agent config not found")
        # Return existing crew agent if already recruited by exact name
        for ex in self.hub.store.agents.values():
            if (ex.get("name") or "").strip().lower() == (cfg.get("name") or "").strip().lower():
                return {"agent": ex, "already": True}
        role_want = str(cfg.get("model_role") or "deep")
        model = self.nm._model_for(role_want) or self.nm._model_for("deep") or self.nm._model_for("")
        agent = self.hub.create_agent({
            "name": cfg["name"],
            "role": cfg.get("role") or "",
            "persona": cfg.get("persona") or "",
            "hue": cfg.get("hue") or "lilac",
            "avatar": cfg.get("avatar") or "crown",
            "model_id": model["id"] if model else "",
        })
        return {"agent": agent, "already": False}
