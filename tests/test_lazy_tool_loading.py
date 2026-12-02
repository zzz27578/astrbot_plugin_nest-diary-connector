from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

PLUGIN_ROOT = Path(__file__).resolve().parents[1]
if str(PLUGIN_ROOT) not in sys.path:
    sys.path.insert(0, str(PLUGIN_ROOT))

from main import PLUGIN_NAME, NestDiaryConnectorPlugin  # noqa: E402
from nest_diary_web.lazy_tool_manager import (  # noqa: E402
    GATEWAY_TOOL_NAME,
    MODULE_TOOLS,
    TOOL_TO_MODULE,
    LazyToolSessionManager,
)

ALL_HEAVY_TOOLS = set(TOOL_TO_MODULE.keys())


class _FakeTool:
    def __init__(self, name: str) -> None:
        self.name = name


class _FakeToolSet:
    def __init__(self, names: list[str] | tuple[str, ...]) -> None:
        self.func_list = [_FakeTool(n) for n in names]

    def names(self) -> list[str]:
        return [t.name for t in self.func_list]

    def get_tool(self, name: str):
        for t in self.func_list:
            if t.name == name:
                return t
        return None

    def get_func(self, name: str):
        return self.get_tool(name)

    def add_tool(self, tool) -> None:
        if self.get_tool(tool.name) is None:
            self.func_list.append(tool)

    def remove_tool(self, name: str) -> None:
        self.func_list = [t for t in self.func_list if t.name != name]


class _FakeRequest:
    def __init__(self, prompt: str, tool_names: list[str]) -> None:
        self.prompt = prompt
        self.system_prompt = "base system"
        self.func_tool = _FakeToolSet(tool_names)
        self.session_id = "sess-1"


class _FakeEvent:
    def __init__(
        self,
        message_str: str = "",
        *,
        sender_id: str = "2950506809",
        is_admin: bool = True,
        extras: dict | None = None,
    ) -> None:
        self.message_str = message_str
        self.unified_msg_origin = "aiocqhttp:FriendMessage:2950506809"
        self._sender_id = sender_id
        self._is_admin = is_admin
        self._extras = extras or {}

    def get_sender_id(self) -> str:
        return self._sender_id

    def get_group_id(self) -> str:
        return ""

    def is_admin(self) -> bool:
        return self._is_admin

    def get_extra(self, key: str, default=None):
        return self._extras.get(key, default)


class TestLazyToolManager(unittest.TestCase):
    def _all_tool_names(self) -> list[str]:
        return [GATEWAY_TOOL_NAME, *sorted(ALL_HEAVY_TOOLS)]

    def test_casual_turn_prunes_all_heavy_tools_and_keeps_gateway(self) -> None:
        mgr = LazyToolSessionManager()
        req = _FakeRequest("今天天气真不错", self._all_tool_names())

        res = mgr.prepare_turn(
            "s1",
            req,
            prompt_text=req.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=6,
            ttl_seconds=900,
            now=100.0,
        )

        self.assertEqual(res.active_modules, set())
        self.assertEqual(set(res.removed_tools), ALL_HEAVY_TOOLS)
        self.assertIn(GATEWAY_TOOL_NAME, req.func_tool.names())
        for name in ALL_HEAVY_TOOLS:
            self.assertNotIn(name, req.func_tool.names())

    def test_keyword_activates_only_matching_module_and_lease_expires(self) -> None:
        now = [100.0]
        mgr = LazyToolSessionManager()

        req1 = _FakeRequest("帮我查一下备忘录", self._all_tool_names())
        res1 = mgr.prepare_turn(
            "s1",
            req1,
            prompt_text=req1.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=1,
            ttl_seconds=60,
            now=now[0],
        )
        self.assertEqual(res1.active_modules, {"memos"})
        for tool in MODULE_TOOLS["memos"]:
            self.assertIn(tool, req1.func_tool.names())
        for tool in MODULE_TOOLS["diary"]:
            self.assertNotIn(tool, req1.func_tool.names())

        # Follow-up turn without keyword uses remaining 1 turn lease
        req2 = _FakeRequest("具体内容是什么", self._all_tool_names())
        res2 = mgr.prepare_turn(
            "s1",
            req2,
            prompt_text=req2.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=1,
            ttl_seconds=60,
            now=now[0] + 1.0,
        )
        self.assertEqual(res2.active_modules, {"memos"})

        # Next turn exceeds ttl_turns=1 -> lease expires
        req3 = _FakeRequest("继续聊别的", self._all_tool_names())
        res3 = mgr.prepare_turn(
            "s1",
            req3,
            prompt_text=req3.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=1,
            ttl_seconds=60,
            now=now[0] + 2.0,
        )
        self.assertEqual(res3.active_modules, set())

        # TTL seconds expiry check
        req4 = _FakeRequest("帮我写日记", self._all_tool_names())
        res4 = mgr.prepare_turn(
            "s1",
            req4,
            prompt_text=req4.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=5,
            ttl_seconds=30,
            now=now[0] + 3.0,
        )
        self.assertEqual(res4.active_modules, {"diary"})

        req5 = _FakeRequest("再看看", self._all_tool_names())
        res5 = mgr.prepare_turn(
            "s1",
            req5,
            prompt_text=req5.prompt,
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
            ttl_turns=5,
            ttl_seconds=30,
            now=now[0] + 35.0,
        )
        self.assertEqual(res5.active_modules, set())

    def test_same_turn_activation_reattaches_pruned_tools_respecting_allowed(self) -> None:
        mgr = LazyToolSessionManager()
        req = _FakeRequest("记得一件事", self._all_tool_names())
        allowed = {"search_memos", "read_memo"}  # write_memo / delete_memo disallowed
        mgr.prepare_turn(
            "s1",
            req,
            prompt_text=req.prompt,
            eligible_modules={"memos", "diary"},
            allowed_tools=allowed,
            mode="tool_only",
            ttl_turns=4,
            ttl_seconds=300,
        )
        self.assertNotIn("search_memos", req.func_tool.names())

        out = mgr.activate_modules_in_turn(
            "s1",
            modules=["memos"],
            eligible_modules={"memos", "diary"},
            allowed_tools=allowed,
            ttl_turns=4,
            ttl_seconds=300,
        )
        self.assertEqual(out["activated"], ["memos"])
        self.assertIn("search_memos", req.func_tool.names())
        self.assertIn("read_memo", req.func_tool.names())
        self.assertNotIn("write_memo", req.func_tool.names())
        self.assertNotIn("delete_memo", req.func_tool.names())

    def test_real_astrbot_toolset_respects_active_flag_and_session_filter(self) -> None:
        from astrbot.core.agent.tool import FunctionTool, ToolSet
        from astrbot.core.provider.entities import ProviderRequest

        def make_tool(name: str, active: bool = True) -> FunctionTool:
            return FunctionTool(
                name=name,
                description=f"tool {name}",
                parameters={"type": "object", "properties": {}},
                active=active,
            )

        mgr = LazyToolSessionManager()
        # Session A has all tools active -> snapshots populated
        req_a = ProviderRequest(
            prompt="帮我写日记",
            session_id="sess-a",
            func_tool=ToolSet([make_tool(n) for n in self._all_tool_names()]),
        )
        mgr.prepare_turn(
            "s-a",
            req_a,
            prompt_text=req_a.prompt or "",
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
        )
        self.assertIsNotNone(req_a.func_tool.get_tool("write_diary"))

        # Session B has write_diary excluded by persona and read_diary marked active=False
        b_tools = [
            make_tool(GATEWAY_TOOL_NAME),
            make_tool("read_diary", active=False),
            make_tool("search_diary", active=True),
        ]
        req_b = ProviderRequest(
            prompt="帮我查日记",
            session_id="sess-b",
            func_tool=ToolSet(b_tools),
        )
        mgr.prepare_turn(
            "s-b",
            req_b,
            prompt_text=req_b.prompt or "",
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
            mode="hybrid",
        )
        self.assertIsNotNone(req_b.func_tool.get_tool("search_diary"))
        # Excluded or inactive tools must never leak back from Session A's snapshots
        self.assertIsNone(req_b.func_tool.get_tool("write_diary"))
        self.assertIsNone(req_b.func_tool.get_tool("read_diary"))

        out = mgr.activate_modules_in_turn(
            "s-b",
            modules=["diary"],
            eligible_modules=set(MODULE_TOOLS.keys()),
            allowed_tools=set(ALL_HEAVY_TOOLS),
        )
        self.assertEqual(out["reattached_tools"], ["search_diary"])
        self.assertIsNone(req_b.func_tool.get_tool("write_diary"))
        self.assertIsNone(req_b.func_tool.get_tool("read_diary"))


class TestConnectorPluginLazyIntegration(unittest.IsolatedAsyncioTestCase):
    def _make_plugin(
        self,
        config: dict | None = None,
        ui_overrides: dict | None = None,
        non_admin_perms: set[str] | None = None,
    ) -> NestDiaryConnectorPlugin:
        plugin = NestDiaryConnectorPlugin.__new__(NestDiaryConnectorPlugin)
        plugin.context = SimpleNamespace()
        plugin.config = config if config is not None else {
            "lazy_tool_loading": True,
            "lazy_activation_mode": "hybrid",
            "lazy_lease_turns": 6,
            "lazy_lease_seconds": 900,
        }
        plugin.runtime = None
        plugin._lazy_tool_manager = LazyToolSessionManager()
        ui = {
            "enable_diary_module": True,
            "enable_media_module": True,
            "enable_impressions_module": True,
            "enable_memos_module": True,
            "auto_impression_from_diary": True,
            "diary_write_prompt": "日记规范测试",
            "impression_prompt": "",
            "memos_write_policy": "admin_only",
            "memos_auto_write_limit_12h": 12,
            "media_auto_save_limit_12h": 10,
            "nest_admin_ids": ["2950506809"],
        }
        if ui_overrides:
            ui.update(ui_overrides)
        plugin._ui_settings = lambda: SimpleNamespace(**ui)
        plugin._configured_admin_ids = lambda: {"2950506809"}
        perms = set(non_admin_perms) if non_admin_perms is not None else {"memo_read", "diary_read", "diary_search", "impression_read"}
        plugin._non_admin_permissions = lambda: perms
        return plugin

    def _all_tool_names(self) -> list[str]:
        return [GATEWAY_TOOL_NAME, *sorted(ALL_HEAVY_TOOLS)]

    async def test_casual_turn_vs_same_turn_gateway_activation(self) -> None:
        plugin = self._make_plugin()
        req = _FakeRequest("晚安呀小莫", self._all_tool_names())
        ev = _FakeEvent("晚安呀小莫")

        await plugin.inject_nest_runtime_policy(ev, req)
        self.assertEqual(req.system_prompt, "base system")
        self.assertIn(GATEWAY_TOOL_NAME, req.func_tool.names())
        for name in ALL_HEAVY_TOOLS:
            self.assertNotIn(name, req.func_tool.names())

        msg = await plugin.nest_activate_tools_tool(ev, modules="diary", reason="补记今天")
        self.assertIn("已激活小窝模块", msg)
        for name in MODULE_TOOLS["diary"]:
            self.assertIn(name, req.func_tool.names())
        self.assertNotIn("write_memo", req.func_tool.names())

    async def test_non_admin_memos_hides_write_and_delete(self) -> None:
        plugin = self._make_plugin()
        req = _FakeRequest("查一下备忘录里有什么", self._all_tool_names())
        ev = _FakeEvent("查一下备忘录里有什么", sender_id="999999", is_admin=False)

        await plugin.inject_nest_runtime_policy(ev, req)
        self.assertIn("search_memos", req.func_tool.names())
        self.assertIn("read_memo", req.func_tool.names())
        self.assertNotIn("write_memo", req.func_tool.names())
        self.assertNotIn("delete_memo", req.func_tool.names())
        self.assertIn("备忘录用于保存", req.system_prompt)
        self.assertNotIn("写日记要求规范", req.system_prompt)

    async def test_managed_cron_forces_diary_memos_impressions(self) -> None:
        plugin = self._make_plugin()
        req = _FakeRequest("执行定时任务", self._all_tool_names())
        ev = _FakeEvent(
            "执行定时任务",
            extras={"cron_payload": {"managed_by": PLUGIN_NAME, "note": "夜间整理"}},
        )

        await plugin.inject_nest_runtime_policy(ev, req)
        self.assertIn("write_diary", req.func_tool.names())
        self.assertIn("write_memo", req.func_tool.names())
        self.assertIn("write_impression", req.func_tool.names())
        self.assertNotIn("attach_media", req.func_tool.names())

    async def test_lazy_disabled_keeps_all_tools_and_removes_gateway(self) -> None:
        plugin = self._make_plugin(config={"lazy_tool_loading": False})
        req = _FakeRequest("帮我写日记", self._all_tool_names())
        ev = _FakeEvent("帮我写日记")

        await plugin.inject_nest_runtime_policy(ev, req)
        self.assertNotIn(GATEWAY_TOOL_NAME, req.func_tool.names())
        for name in ALL_HEAVY_TOOLS:
            self.assertIn(name, req.func_tool.names())

    async def test_astrbot_430_cron_wakeup_hydrates_managed_job_payload(self) -> None:
        plugin = self._make_plugin()
        managed_job = SimpleNamespace(
            job_id="cron-managed-430",
            payload={"managed_by": PLUGIN_NAME, "note": "夜间整理"},
        )

        async def get_cron_job(job_id: str):
            return managed_job if job_id == "cron-managed-430" else None

        plugin.context = SimpleNamespace(
            cron_manager=SimpleNamespace(db=SimpleNamespace(get_cron_job=get_cron_job))
        )
        req = _FakeRequest("执行定时任务", self._all_tool_names())
        ev = _FakeEvent("执行定时任务", sender_id="555", is_admin=False)
        ev.source = "cron"
        ev.source_id = "cron-managed-430"
        ev.set_extra = lambda k, v: ev._extras.__setitem__(k, v)

        await plugin.inject_nest_runtime_policy(ev, req)
        self.assertIn("write_diary", req.func_tool.names())
        self.assertIn("write_memo", req.func_tool.names())
        self.assertIn("write_impression", req.func_tool.names())
        self.assertNotIn("attach_media", req.func_tool.names())


if __name__ == "__main__":
    unittest.main()
