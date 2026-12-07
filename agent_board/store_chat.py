"""ACP/chat and harness-facing Board wrapper methods.

Split from store.py to keep the core coordination store within the repository
file-size budget. Methods intentionally keep their original signatures and use
the host Board instance's lock/runner/chat attributes.
"""
from __future__ import annotations

from collections import OrderedDict
import functools
import json
import threading
import time

from .chat_runtime import DEFAULT_CONTEXT_BUDGET
from . import handoff_state

_CHAT_DETAIL_BYTES_CACHE: OrderedDict[tuple, bytes] = OrderedDict()
_CHAT_BYTES_LOCK = threading.Lock()
_CHAT_BYTES_MAX = 64
_CHAT_PREWARM_LOCK = threading.Lock()
_CHAT_PREWARM_INFLIGHT: set[tuple] = set()


class BoardChatMixin:
    def _attach_chain(self, detail: dict) -> dict:
        if isinstance(detail, dict) and detail.get("id") and getattr(self, "chains", None) is not None:
            detail["activeChain"] = self.chains.get_active_run(int(detail["id"]))
        return detail
    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if getattr(cls, "_handoff_wrapped", False):
            return
        if "cockpit" in cls.__dict__:
            orig_cockpit = cls.__dict__["cockpit"]

            @functools.wraps(orig_cockpit)
            def _wrapped_cockpit(self, *args, **kw):
                res = orig_cockpit(self, *args, **kw)
                if isinstance(res, dict):
                    handoff_state.augment_cockpit_handoffs(res, self.storage)
                return res

            cls.cockpit = _wrapped_cockpit
        if "query_tasks" in cls.__dict__:
            orig_query = cls.__dict__["query_tasks"]

            @functools.wraps(orig_query)
            def _wrapped_query_tasks(self, *args, **kw):
                res = orig_query(self, *args, **kw)
                if isinstance(res, dict) and isinstance(res.get("items"), list):
                    handoff_state.enrich_tasks_with_handoff(res["items"], self.storage)
                return res

            cls.query_tasks = _wrapped_query_tasks
        if "task_detail" in cls.__dict__:
            orig_detail = cls.__dict__["task_detail"]

            @functools.wraps(orig_detail)
            def _wrapped_task_detail(self, *args, **kw):
                res = orig_detail(self, *args, **kw)
                if isinstance(res, dict) and res.get("ok") and isinstance(res.get("task"), dict):
                    handoff_state.enrich_task_detail(res["task"], res.get("chats") or [], self.storage)
                return res

            cls.task_detail = _wrapped_task_detail
        cls._handoff_wrapped = True

    def open_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            context = payload.get("context") if isinstance(payload.get("context"), dict) else {}
            if not context and any(k in payload for k in ("source", "sourceChatId", "sourceRunId", "instruction")):
                context = {
                    "source": payload.get("source") or "auto",
                    "sourceChatId": payload.get("sourceChatId") or 0,
                    "sourceRunId": payload.get("sourceRunId") or 0,
                    "instruction": payload.get("instruction") or "",
                }
            detail = self.chat.open_chat(
                task_id=int(payload.get("taskId") or payload.get("task_id") or 0),
                harness=str(payload.get("harness") or "devin"),
                cwd=str(payload.get("cwd") or ""),
                model=str(payload.get("model") or ""),
                permission_mode=str(payload.get("permissionMode") or payload.get("permission_mode") or "default"),
                effort=str(payload.get("effort") or "") if "effort" in payload else None,
                actor=actor,
                seed_prompt=str(payload.get("seedPrompt") or payload.get("initialMessage") or ""),
                context=context,
                force_seed=bool(payload.get("forceSeed") or payload.get("force_seed")),
                chat_id=int(payload.get("chatId") or payload.get("chat_id") or 0),
                new_session=bool(payload.get("newSession") or payload.get("new_session")),
                title=str(payload.get("title") or ""),
                isolation=str(payload.get("isolation") or ""),
                project_key=str(payload.get("projectKey") or "") if "projectKey" in payload else None,
                mcp_config=payload.get("mcpConfig") if isinstance(payload.get("mcpConfig"), dict) else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_acp_chats(self, task_id: int | None = None, harness: str = "", include_closed: bool = False, limit: int = 60, offset: int = 0, q: str = "", client: str = "", project_key: str = "") -> dict:
        try:
            page = self.chat.list_chats_page(task_id=task_id, harness=harness, include_closed=include_closed, limit=limit, offset=offset, q=q, client=client, project_key=project_key)
            if offset == 0 and not q and not client:
                self._prewarm_recent_chats(page.get("items") or [], limit=60)
            return {"ok": True, **page}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "items": [], "total": 0, "limit": limit, "offset": offset, "hasMore": False}

    def _prewarm_recent_chats(self, items: list[dict], limit: int = 60) -> None:
        cids = [int((it or {}).get("id") or 0) for it in (items or [])[:3] if int((it or {}).get("id") or 0) > 0]
        if not cids:
            return
        pw_key = (id(self), tuple(cids))
        with _CHAT_PREWARM_LOCK:
            if pw_key in _CHAT_PREWARM_INFLIGHT:
                return
            _CHAT_PREWARM_INFLIGHT.add(pw_key)

        def _run():
            try:
                for cid in cids:
                    self.get_acp_chat_bytes(cid, limit=limit)
            except Exception:
                pass
            finally:
                with _CHAT_PREWARM_LOCK:
                    _CHAT_PREWARM_INFLIGHT.discard(pw_key)

        threading.Thread(target=_run, name="chat-detail-prewarm", daemon=True).start()

    def update_acp_chat(self, payload: dict, actor: str = "") -> dict:
        del actor
        try:
            detail = self.chat.update_chat_settings(
                int(payload.get("chatId") or payload.get("chat_id") or payload.get("id") or 0),
                model=payload.get("model") if "model" in payload else None,
                permission_mode=(payload.get("permissionMode") if "permissionMode" in payload else payload.get("permission_mode")) if ("permissionMode" in payload or "permission_mode" in payload) else None,
                effort=payload.get("effort") if "effort" in payload else None,
                cwd=payload.get("cwd") if "cwd" in payload else None,
                title=payload.get("title") if "title" in payload else None,
                project_key=str(payload.get("projectKey") or "") if "projectKey" in payload else None,
                bridge_mode=str(payload.get("bridgeMode") or "") if "bridgeMode" in payload else None,
                mcp_config=payload.get("mcpConfig") if isinstance(payload.get("mcpConfig"), dict) else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def acp_chat_diff(self, chat_id) -> dict:
        try:
            return self.chat.workspace_diff(int(chat_id))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def fork_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.fork_chat(
                int(payload.get("chatId") or payload.get("chat_id") or payload.get("id") or 0),
                target_harness=str(payload.get("harness") or payload.get("targetHarness") or ""),
                cwd=str(payload.get("cwd") or ""),
                model=str(payload.get("model") or ""),
                permission_mode=str(payload.get("permissionMode") or payload.get("permission_mode") or ""),
                effort=str(payload.get("effort") or "") if "effort" in payload else None,
                actor=actor,
                instruction=str(payload.get("instruction") or ""),
                project_key=str(payload.get("projectKey") or "") if "projectKey" in payload else None,
                mcp_config=payload.get("mcpConfig") if isinstance(payload.get("mcpConfig"), dict) else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def open_acp_chat_terminal(self, payload: dict) -> dict:
        try:
            return self.chat.open_in_terminal(int(payload.get("chatId") or payload.get("chat_id") or payload.get("id") or 0))
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def build_acp_context(self, payload: dict, actor: str = "") -> dict:
        try:
            context = payload.get("context") if isinstance(payload.get("context"), dict) else payload
            return self.chat.build_context_seed(
                task_id=int(payload.get("taskId") or payload.get("task_id") or 0),
                target_harness=str(payload.get("harness") or payload.get("targetHarness") or ""),
                source=str(context.get("source") or "auto"),
                source_chat_id=int(context.get("sourceChatId") or context.get("source_chat_id") or 0),
                source_run_id=int(context.get("sourceRunId") or context.get("source_run_id") or 0),
                instruction=str(context.get("instruction") or ""),
                budget=int(context.get("budget") or DEFAULT_CONTEXT_BUDGET),
            )
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_acp_chat(self, chat_id, *, after_id: int = 0, updated_after: float = 0.0, limit: int = 60) -> dict:
        try:
            cid = int(chat_id)
            detail = self._attach_chain(
                self.chat.detail(cid, after_id=int(after_id or 0), updated_after=float(updated_after or 0.0), limit=int(limit or 60))
            )
            if not detail.get("incremental"):
                msgs = detail.get("messages") or []
                detail["hasMore"] = bool(msgs and self.storage.has_older_chat_messages(cid, int(msgs[0]["id"])))
                detail["hasNewer"] = False
                detail["questionIndex"] = self.storage.list_chat_question_index(cid)
            elif detail.get("messagesDelta"):
                detail["questionIndex"] = self.storage.list_chat_question_index(cid)
            return {"ok": True, "chat": detail}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def get_acp_chat_bytes(self, chat_id, *, after_id: int = 0, updated_after: float = 0.0, limit: int = 60) -> tuple[int, bytes]:
        aid = int(after_id or 0)
        ua = float(updated_after or 0.0)
        lim = max(20, min(300, int(limit or 60)))
        cid = int(chat_id)
        cache_key = None
        if aid == 0 and ua == 0.0:
            sess = self.storage.get_chat_session(cid)
            if sess:
                st = self.chat._state(cid)
                with st.lock:
                    live = bool(st.prompt_active or st.booting or st.seed_sending)
                if not live and str(sess.get("status") or "") not in ("starting", "running"):
                    fp = self.storage.get_chat_messages_fingerprint(cid)
                    chain = self.chains.get_active_run(cid) if getattr(self, "chains", None) is not None else None
                    chain_sig = (int(chain.get("id") or 0), str(chain.get("status") or ""), str(chain.get("updatedAt") or "")) if isinstance(chain, dict) else None
                    cache_key = (id(self), cid, lim, float(sess.get("updated_at") or 0.0), str(sess.get("status") or ""), fp, chain_sig)
                    with _CHAT_BYTES_LOCK:
                        hit = _CHAT_DETAIL_BYTES_CACHE.get(cache_key)
                        if hit is not None:
                            _CHAT_DETAIL_BYTES_CACHE.move_to_end(cache_key)
                            return 200, hit
        res = self.get_acp_chat(cid, after_id=aid, updated_after=ua, limit=lim)
        payload = json.dumps(res, ensure_ascii=False).encode("utf-8")
        if not res.get("ok"):
            return 404, payload
        chat_obj = res.get("chat") or {}
        if cache_key is not None and not chat_obj.get("running") and not chat_obj.get("booting"):
            with _CHAT_BYTES_LOCK:
                _CHAT_DETAIL_BYTES_CACHE[cache_key] = payload
                _CHAT_DETAIL_BYTES_CACHE.move_to_end(cache_key)
                while len(_CHAT_DETAIL_BYTES_CACHE) > _CHAT_BYTES_MAX:
                    _CHAT_DETAIL_BYTES_CACHE.popitem(last=False)
        return 200, payload

    def get_acp_chat_messages(
        self,
        chat_id,
        *,
        before_id: int = 0,
        after_id: int = 0,
        around_id: int = 0,
        limit: int = 80,
    ) -> dict:
        try:
            from .chat_runtime_support import _message_public

            cid = int(chat_id)
            chat = self.storage.get_chat_session(cid)
            if not chat:
                return {"ok": False, "error": f"聊天会话 #{cid} 不存在"}
            lim = max(1, min(200, int(limit or 80)))
            bid = int(before_id or 0)
            aid = int(after_id or 0)
            ar_id = int(around_id or 0)
            if ar_id > 0:
                b_cnt = max(8, min(30, lim // 3))
                a_cnt = max(20, lim - b_cnt)
                win = self.storage.list_chat_messages_around(cid, ar_id, before_count=b_cnt, after_count=a_cnt)
            elif bid > 0:
                win = self.storage.list_chat_messages_before(cid, bid, limit=lim)
                win["hasNewer"] = bool(win["messages"] and self.storage.has_newer_chat_messages(cid, int(win["messages"][-1]["id"])))
            elif aid > 0:
                win = self.storage.list_chat_messages_after(cid, aid, limit=lim)
                win["hasMore"] = bool(win["messages"] and self.storage.has_older_chat_messages(cid, int(win["messages"][0]["id"])))
            else:
                rows = self.storage.list_chat_messages(cid, limit=lim)
                win = {
                    "messages": rows,
                    "hasMore": bool(rows and self.storage.has_older_chat_messages(cid, int(rows[0]["id"]))),
                    "hasNewer": False,
                }
            res = {
                "ok": True,
                "chatId": cid,
                "messages": [_message_public(m) for m in (win.get("messages") or [])],
                "hasMore": bool(win.get("hasMore")),
                "hasNewer": bool(win.get("hasNewer")),
                "questionIndex": self.storage.list_chat_question_index(cid),
            }
            if win.get("aroundId"):
                res["aroundId"] = int(win["aroundId"])
            return res
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def steer_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.steer_message(
                int(payload.get("chatId") or payload.get("chat_id") or 0),
                mode=str(payload.get("mode") or "queue"),
                text=str(payload.get("text") or payload.get("message") or ""),
                queue_id=str(payload.get("queueId") or payload.get("queue_id") or ""),
                actor=actor,
                model=str(payload.get("model") or ""),
                permission_mode=str(payload.get("permissionMode") or payload.get("permission_mode") or ""),
                effort=str(payload.get("effort") or "") if "effort" in payload else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def search_conversations(
        self,
        q: str,
        *,
        scope: str = "all",
        project_key: str = "",
        harness: str = "",
        limit: int = 40,
    ) -> dict:
        try:
            items = self.storage.search_all_conversations(
                q, scope=scope, project_key=project_key, harness=harness, limit=limit
            )
            return {"ok": True, "items": items, "total": len(items), "q": str(q or "")}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "items": [], "total": 0}

    def send_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.send_message(
                int(payload.get("chatId") or payload.get("chat_id") or 0),
                str(payload.get("text") or payload.get("message") or ""),
                actor=actor,
                model=str(payload.get("model") or ""),
                permission_mode=str(payload.get("permissionMode") or payload.get("permission_mode") or ""),
                effort=str(payload.get("effort") or "") if "effort" in payload else None,
                handoff_sources=payload.get("handoffSources") if isinstance(payload.get("handoffSources"), list) else None,
                file_attachments=payload.get("fileAttachments") if isinstance(payload.get("fileAttachments"), list) else None,
                harness=str(payload.get("harness") or ""),
                task_id=int(payload.get("taskId") or payload.get("task_id") or 0),
                cwd=str(payload.get("cwd") or ""),
                project_key=str(payload.get("projectKey") or "") if "projectKey" in payload else None,
                mcp_config=payload.get("mcpConfig") if isinstance(payload.get("mcpConfig"), dict) else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def upload_chat_attachment(self, payload: dict) -> dict:
        try:
            item = self.chat.save_attachment(
                str(payload.get("name") or "attachment"),
                str(payload.get("mime") or ""),
                str(payload.get("data") or ""),
            )
            return {"ok": True, "attachment": item, "url": f"/_board/api/chat/file?id={item['id']}"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def cancel_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.cancel(int(payload.get("chatId") or payload.get("chat_id") or 0), actor=actor)
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def resend_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            has_text = "text" in payload or "message" in payload
            raw_text = payload.get("text") if "text" in payload else payload.get("message")
            detail = self.chat.rollback_and_resend(
                int(payload.get("chatId") or payload.get("chat_id") or 0),
                int(payload.get("messageId") or payload.get("message_id") or 0),
                text=str(raw_text) if has_text and raw_text is not None else None,
                actor=actor,
                model=str(payload.get("model") or ""),
                permission_mode=str(payload.get("permissionMode") or payload.get("permission_mode") or ""),
                effort=str(payload.get("effort") or "") if "effort" in payload else None,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def close_acp_chat(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.close(int(payload.get("chatId") or payload.get("chat_id") or 0), actor=actor)
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def resolve_acp_permission(self, payload: dict, actor: str = "") -> dict:
        try:
            result = self.chat.resolve_permission(
                int(payload.get("permissionId") or payload.get("permission_id") or 0),
                option_id=str(payload.get("optionId") or payload.get("option_id") or ""),
                actor=actor,
            )
            return {"ok": True, **result}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def set_acp_config(self, payload: dict, actor: str = "") -> dict:
        try:
            detail = self.chat.set_config_option(
                int(payload.get("chatId") or payload.get("chat_id") or 0),
                str(payload.get("configId") or payload.get("config_id") or ""),
                payload.get("value"),
                actor=actor,
            )
            return {"ok": True, "chat": self._attach_chain(detail)}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def list_harnesses(self, force_probe: bool = False) -> dict:
        return {"ok": True, **self.runner.list_harnesses(force_probe=force_probe)}

    def configure_harness(
        self,
        harness_id: str,
        *,
        model: str | None = None,
        effort: str | None = None,
        permission_mode: str | None = None,
        actor: str = "",
    ) -> dict:
        res = self.runner.configure_harness(
            harness_id, model=model, effort=effort, permission_mode=permission_mode
        )
        if res.get("ok"):
            self.notify_change("harness_config", actor=actor,
                               payload={"harness": harness_id, "model": bool(model),
                                        "effort": bool(effort), "permissionMode": permission_mode or ""})
        return res

    def set_task_worktree(self, task_id, worktree_path: str, *, actor: str = "operator", note: str = "") -> dict:
        try:
            tid = int(task_id)
        except (TypeError, ValueError):
            return {"ok": False, "error": f"无效任务 ID: {task_id}"}
        with self.lock:
            task = self._find(tid)
            if not task:
                return {"ok": False, "error": f"任务 #{tid} 不存在或非活跃"}
            task["worktree"] = str(worktree_path or "")[:512]
            task["updated_at"] = time.time()
            if note:
                self._say_locked(task, actor or "operator", note[:400])
            self._save(event_type="worktree_update", task_id=tid, actor=actor)
            return {"ok": True, "taskId": tid, "worktree": task["worktree"]}

    def switch_harness(
        self,
        task_id,
        target_harness: str,
        *,
        actor: str = "operator",
        model: str = "",
        exec_mode: str = "handoff",
        permission_mode: str = "default",
        effort: str = "",
        instruction: str = "",
        cwd: str = "",
        isolation: str = "shared",
        cancel_running: bool = True,
        timeout_sec: int = 900,
        is_local: bool = False,
        open_client: bool = True,
    ) -> dict:
        return self.runner.switch_and_dispatch(
            task_id,
            target_harness,
            actor=actor,
            model=model,
            exec_mode=exec_mode,
            permission_mode=permission_mode,
            effort=effort,
            instruction=instruction,
            cwd=cwd,
            isolation=isolation,
            cancel_running=cancel_running,
            timeout_sec=timeout_sec,
            is_local=is_local,
            open_client=open_client,
        )
