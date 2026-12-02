"""按需惰性工具加载与会话租约管理（小窝主插件）。"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass, field
from typing import Any


MODULE_ORDER: tuple[str, ...] = ("diary", "memos", "media", "impressions", "nest_core")

MODULE_LABELS: dict[str, str] = {
    "diary": "日记",
    "memos": "备忘录",
    "media": "媒体库",
    "impressions": "人物印象",
    "nest_core": "小窝管理",
}

MODULE_TOOLS: dict[str, tuple[str, ...]] = {
    "diary": ("write_diary", "read_diary", "search_diary", "push_diary"),
    "memos": ("write_memo", "search_memos", "read_memo", "delete_memo"),
    "media": ("attach_media", "send_media"),
    "impressions": ("list_impressions", "read_impression", "write_impression", "delete_impression"),
    "nest_core": ("nest_status", "bind_notebook_origin"),
}

TOOL_TO_MODULE: dict[str, str] = {
    tool_name: module_name
    for module_name, tool_names in MODULE_TOOLS.items()
    for tool_name in tool_names
}

GATEWAY_TOOL_NAME = "nest_activate_tools"

MODULE_ALIASES: dict[str, str] = {
    "diary": "diary",
    "日记": "diary",
    "日记本": "diary",
    "memo": "memos",
    "memos": "memos",
    "备忘": "memos",
    "备忘录": "memos",
    "纸条": "memos",
    "media": "media",
    "媒体": "media",
    "媒体库": "media",
    "相册": "media",
    "图片": "media",
    "impression": "impressions",
    "impressions": "impressions",
    "印象": "impressions",
    "人物印象": "impressions",
    "nest_core": "nest_core",
    "core": "nest_core",
    "小窝": "nest_core",
    "小窝管理": "nest_core",
    "管理": "nest_core",
}

MODULE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "diary": (
        "日记",
        "写日记",
        "记日记",
        "翻日记",
        "查日记",
        "读日记",
        "推送日记",
        "diary",
        "nightly_archive",
        "write_diary",
        "read_diary",
        "search_diary",
        "push_diary",
    ),
    "memos": (
        "备忘",
        "纸条",
        "记住",
        "记得",
        "账号",
        "密码",
        "密钥",
        "名言",
        "待办",
        "约定",
        "提醒我",
        "memo",
        "remember",
        "write_memo",
        "search_memos",
        "read_memo",
        "delete_memo",
    ),
    "media": (
        "媒体库",
        "相册",
        "归档",
        "原图",
        "发图",
        "存图",
        "保存图片",
        "找图片",
        "发图片",
        "media",
        "attach_media",
        "send_media",
    ),
    "impressions": (
        "人物印象",
        "印象",
        "性格",
        "喜好",
        "人物档案",
        "impression",
        "list_impressions",
        "read_impression",
        "write_impression",
        "delete_impression",
    ),
    "nest_core": (
        "小窝状态",
        "绑定日记本",
        "协议来源",
        "nest_status",
        "bind_notebook",
    ),
}

GENERAL_RECALL_KEYWORDS: tuple[str, ...] = (
    "小窝",
    "回忆",
    "记忆",
    "memory",
)


@dataclass
class ModuleLease:
    remaining_turns: int
    expires_at: float


@dataclass
class LiveRequestContext:
    func_tool: Any
    allowed_tools: set[str]
    request_id: int
    updated_at: float
    available_tools: set[str] = field(default_factory=set)


def _is_tool_active(tool_obj: Any) -> bool:
    return tool_obj is not None and bool(getattr(tool_obj, "active", True))


@dataclass
class TurnResolution:
    active_modules: set[str]
    matched_modules: set[str]
    leased_modules: set[str]
    kept_tools: list[str]
    removed_tools: list[str]
    gateway_kept: bool


class LazyToolSessionManager:
    """管理小窝工具按需裁剪、关键词唤醒、会话租约及同轮回写。"""

    def __init__(self, max_live_age_seconds: float = 1800.0) -> None:
        self._lock = threading.Lock()
        self._leases: dict[str, dict[str, ModuleLease]] = {}
        self._snapshots: dict[str, Any] = {}
        self._live_requests: dict[str, LiveRequestContext] = {}
        self._last_turn_request_ids: dict[str, int] = {}
        self._max_live_age_seconds = max_live_age_seconds

    @staticmethod
    def match_modules_for_text(text: str) -> set[str]:
        lowered = (text or "").lower()
        if not lowered:
            return set()
        matched: set[str] = set()
        for module_name, keywords in MODULE_KEYWORDS.items():
            if any(kw in lowered for kw in keywords):
                matched.add(module_name)
        if any(kw in lowered for kw in GENERAL_RECALL_KEYWORDS):
            matched.update({"memos", "diary"})
        return matched

    @staticmethod
    def parse_requested_modules(raw_modules: str, eligible_modules: set[str]) -> tuple[list[str], list[str]]:
        text = str(raw_modules or "").strip()
        if not text or text.lower() in {"all", "全部", "*"}:
            return [m for m in MODULE_ORDER if m in eligible_modules], []

        normalized = text.replace("，", ",").replace("、", ",").replace(";", ",").replace("；", ",").replace(" ", ",")
        requested: list[str] = []
        unknown: list[str] = []
        for token in normalized.split(","):
            item = token.strip().lower()
            if not item:
                continue
            if item in {"all", "全部", "*"}:
                return [m for m in MODULE_ORDER if m in eligible_modules], unknown
            mapped = MODULE_ALIASES.get(item)
            if mapped:
                if mapped not in requested:
                    requested.append(mapped)
            else:
                unknown.append(token.strip())
        return requested, unknown

    def _prune_expired_locked(self, now: float) -> None:
        empty_sessions: list[str] = []
        for session_key, mod_map in self._leases.items():
            expired = [
                mod
                for mod, lease in mod_map.items()
                if lease.expires_at <= now or lease.remaining_turns <= 0
            ]
            for mod in expired:
                mod_map.pop(mod, None)
            if not mod_map:
                empty_sessions.append(session_key)
        for session_key in empty_sessions:
            self._leases.pop(session_key, None)

        stale_reqs = [
            key
            for key, ctx in self._live_requests.items()
            if (now - ctx.updated_at) > self._max_live_age_seconds
        ]
        for key in stale_reqs:
            self._live_requests.pop(key, None)

    def grant_lease(
        self,
        session_key: str,
        modules: set[str] | list[str],
        *,
        ttl_turns: int,
        ttl_seconds: int,
        now: float | None = None,
    ) -> None:
        if ttl_turns <= 0 or ttl_seconds <= 0 or not modules:
            return
        ts = time.monotonic() if now is None else now
        expires_at = ts + float(ttl_seconds)
        with self._lock:
            self._prune_expired_locked(ts)
            mod_map = self._leases.setdefault(session_key, {})
            for mod in modules:
                if mod not in MODULE_TOOLS:
                    continue
                existing = mod_map.get(mod)
                if existing is not None:
                    mod_map[mod] = ModuleLease(
                        remaining_turns=max(existing.remaining_turns, int(ttl_turns)),
                        expires_at=max(existing.expires_at, expires_at),
                    )
                else:
                    mod_map[mod] = ModuleLease(
                        remaining_turns=int(ttl_turns),
                        expires_at=expires_at,
                    )

    def active_leases(self, session_key: str, *, now: float | None = None) -> set[str]:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._prune_expired_locked(ts)
            return set(self._leases.get(session_key, {}).keys())

    def prepare_turn(
        self,
        session_key: str,
        request: Any,
        *,
        prompt_text: str,
        eligible_modules: set[str],
        allowed_tools: set[str],
        mode: str = "hybrid",
        ttl_turns: int = 6,
        ttl_seconds: int = 900,
        forced_modules: set[str] | None = None,
        now: float | None = None,
    ) -> TurnResolution:
        ts = time.monotonic() if now is None else now
        req_id = id(request) if request is not None else 0
        func_tool = getattr(request, "func_tool", None) if request is not None else None

        with self._lock:
            self._prune_expired_locked(ts)
            mod_map = self._leases.get(session_key, {})
            leased_before = {m for m in mod_map if m in eligible_modules}
            is_new_request = (req_id == 0) or (self._last_turn_request_ids.get(session_key) != req_id)
            if is_new_request and req_id != 0:
                self._last_turn_request_ids[session_key] = req_id

            # Capture active tool snapshots before pruning so gateway activation can re-add them same-turn.
            # Track which heavy tools were actually present and active on this request so persona/session
            # filtering in AstrBot 4.30 is never bypassed by snapshots captured from another session.
            prev_live = self._live_requests.get(session_key)
            request_available: set[str] | None = None
            if func_tool is not None and hasattr(func_tool, "get_tool"):
                present_active: set[str] = set()
                for tool_name in TOOL_TO_MODULE:
                    tool_obj = func_tool.get_tool(tool_name)
                    if _is_tool_active(tool_obj):
                        self._snapshots[tool_name] = tool_obj
                        present_active.add(tool_name)
                if not is_new_request and prev_live is not None and prev_live.request_id == req_id and prev_live.available_tools:
                    request_available = set(prev_live.available_tools) | present_active
                else:
                    request_available = present_active

            effective_allowed_tools = (
                set(allowed_tools) & request_available
                if request_available is not None
                else set(allowed_tools)
            )
            effective_eligible_modules = (
                {
                    mod
                    for mod in eligible_modules
                    if any(t in effective_allowed_tools for t in MODULE_TOOLS.get(mod, ()))
                }
                if request_available is not None
                else set(eligible_modules)
            )
            leased_before &= effective_eligible_modules

            if is_new_request and mod_map:
                for mod in list(mod_map.keys()):
                    mod_map[mod].remaining_turns -= 1
                    if mod_map[mod].remaining_turns <= 0 or mod_map[mod].expires_at <= ts:
                        mod_map.pop(mod, None)
                if not mod_map:
                    self._leases.pop(session_key, None)

            matched = set()
            if mode != "tool_only":
                matched = self.match_modules_for_text(prompt_text) & effective_eligible_modules

            forced = (forced_modules or set()) & effective_eligible_modules
            active_modules = (leased_before | matched | forced) & effective_eligible_modules

            # Grant or refresh lease for keyword-matched / forced modules so follow-up turns stay warm.
            to_refresh = matched | forced
            if to_refresh and ttl_turns > 0 and ttl_seconds > 0:
                expires_at = ts + float(ttl_seconds)
                target_map = self._leases.setdefault(session_key, {})
                for mod in to_refresh:
                    existing = target_map.get(mod)
                    if existing is not None:
                        target_map[mod] = ModuleLease(
                            remaining_turns=max(existing.remaining_turns, int(ttl_turns)),
                            expires_at=max(existing.expires_at, expires_at),
                        )
                    else:
                        target_map[mod] = ModuleLease(
                            remaining_turns=int(ttl_turns),
                            expires_at=expires_at,
                        )

            self._live_requests[session_key] = LiveRequestContext(
                func_tool=func_tool,
                allowed_tools=effective_allowed_tools,
                request_id=req_id,
                updated_at=ts,
                available_tools=set(request_available) if request_available is not None else set(),
            )

        kept_tools: list[str] = []
        removed_tools: list[str] = []

        if func_tool is not None and hasattr(func_tool, "get_tool") and hasattr(func_tool, "remove_tool"):
            for tool_name, module_name in TOOL_TO_MODULE.items():
                tool_obj = func_tool.get_tool(tool_name)
                present = tool_obj is not None
                should_keep = (module_name in active_modules) and (tool_name in effective_allowed_tools)
                if should_keep:
                    if _is_tool_active(tool_obj):
                        kept_tools.append(tool_name)
                    elif tool_name in self._snapshots and hasattr(func_tool, "add_tool"):
                        func_tool.add_tool(self._snapshots[tool_name])
                        kept_tools.append(tool_name)
                else:
                    if present:
                        func_tool.remove_tool(tool_name)
                        removed_tools.append(tool_name)

            has_inactive_eligible = bool(effective_eligible_modules - active_modules)
            keep_gateway = (mode != "keyword_only") and has_inactive_eligible
            if not keep_gateway and func_tool.get_tool(GATEWAY_TOOL_NAME) is not None:
                func_tool.remove_tool(GATEWAY_TOOL_NAME)
        else:
            keep_gateway = (mode != "keyword_only") and bool(effective_eligible_modules - active_modules)

        return TurnResolution(
            active_modules=active_modules,
            matched_modules=matched,
            leased_modules=leased_before,
            kept_tools=kept_tools,
            removed_tools=removed_tools,
            gateway_kept=keep_gateway,
        )

    def activate_modules_in_turn(
        self,
        session_key: str,
        modules: list[str],
        *,
        eligible_modules: set[str],
        allowed_tools: set[str],
        ttl_turns: int = 6,
        ttl_seconds: int = 900,
    ) -> dict[str, Any]:
        ts = time.monotonic()
        activated: list[str] = []
        blocked: list[str] = []
        reattached_tools: list[str] = []

        for mod in modules:
            if mod in eligible_modules:
                if mod not in activated:
                    activated.append(mod)
            else:
                if mod not in blocked:
                    blocked.append(mod)

        if activated:
            self.grant_lease(
                session_key,
                activated,
                ttl_turns=ttl_turns,
                ttl_seconds=ttl_seconds,
                now=ts,
            )

        with self._lock:
            live = self._live_requests.get(session_key)
            func_tool = live.func_tool if live is not None else None
            effective_allowed = set(allowed_tools)
            if live is not None:
                effective_allowed &= live.allowed_tools

            if func_tool is not None and hasattr(func_tool, "add_tool") and hasattr(func_tool, "get_tool"):
                for mod in activated:
                    for tool_name in MODULE_TOOLS.get(mod, ()):
                        if tool_name not in effective_allowed:
                            continue
                        tool_obj = self._snapshots.get(tool_name)
                        if not _is_tool_active(tool_obj):
                            continue
                        if not _is_tool_active(func_tool.get_tool(tool_name)):
                            func_tool.add_tool(tool_obj)
                        reattached_tools.append(tool_name)

        return {
            "activated": activated,
            "blocked": blocked,
            "reattached_tools": reattached_tools,
        }
