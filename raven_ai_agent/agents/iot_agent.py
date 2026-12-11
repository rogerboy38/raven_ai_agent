"""@iot -- the IoT bot, on the agent's provider layer (TASKS-472 E.6).

It asks the same provider client as ``@ai``: ``default_provider``, then
``fallback_provider`` from AI Agent Settings (``llm_call.call_llm``), with its
own system prompt. It no longer reads IoT Ollama Settings and no longer calls
an Ollama host's native ``/api/generate``, ``/api/tags`` or ``/api/pull``.
Whether it runs at all is AI Agent Settings.enabled (E.2), checked before it
is built. Sensor readings are not handled here: they go through the IoT
skills and the sensor APIs, which this change does not touch.
"""

import platform
import time

import frappe
import psutil

IOT_SYSTEM_PROMPT = (
    "You are the IoT assistant of an educational IoT project: Raspberry Pi "
    "devices, sensors (temperature, humidity, motion, light) and the ERPNext "
    "site that stores their readings. Answer briefly and practically. You "
    "cannot read live sensor values here; for those, users ask @ai with a "
    "sensor command. Answer in the language of the question (English or "
    "Spanish)."
)

PULL_REMOVED = (
    "Pulling models is no longer available: @iot uses the AI provider set in "
    "AI Agent Settings. / Ya no se pueden descargar modelos: @iot usa el "
    "proveedor de IA configurado en AI Agent Settings."
)


class IoTAgent:
    """IoT bot: help, a question to the AI provider, provider status, host info."""

    def __init__(self, user=None, channel_id=None, message_name=None):
        from raven_ai_agent.api import ai_settings

        self.user = user or frappe.session.user
        # TASKS-490 A7: where the audit row of a provider call points.
        self.channel_id = channel_id
        self.message_name = message_name
        # Strict (E.4): raises AISettingsUnavailable; the caller reports it.
        self.settings = ai_settings.load_settings()

    def process_command(self, query):
        """Route IoT commands."""
        query = (query or "").strip()
        cmd = query.lower()
        if cmd in ("help", ""):
            return self._help()
        if cmd.startswith("ask "):
            return self._ask(query[4:].strip())
        if cmd in ("status", "models"):
            return self._status()
        if cmd.startswith("pull "):
            return {"success": False, "response": PULL_REMOVED}
        if cmd == "sysinfo":
            return self._system_info()
        return self._ask(query)

    def _help(self):
        h = "## IoT Bot Commands\n\n"
        h += "| Command | Description |\n|---------|-------------|\n"
        h += "| `@iot ask <prompt>` | Ask the AI provider |\n"
        h += "| `@iot status` | AI provider in use |\n"
        h += "| `@iot sysinfo` | Server system info |\n"
        h += "| `@iot <anything>` | Direct AI query |\n"
        return {"success": True, "response": h}

    def _providers(self):
        from raven_ai_agent.api import ai_settings

        return ai_settings.providers_in_use(self.settings)

    def _ask(self, prompt):
        """One question to default_provider, then fallback_provider."""
        from raven_ai_agent.api import llm_call
        from raven_ai_agent.providers import get_provider

        from raven_ai_agent.api import ai_settings

        messages = [
            {"role": "system", "content": IOT_SYSTEM_PROMPT},
            {"role": "user", "content": prompt or "help"},
        ]
        from raven_ai_agent.api import route_trace

        ref = ai_settings.new_ref()
        started = time.monotonic()
        # TASKS-502 A7.4: the attempts and the calls of this question, for
        # its audit row
        with route_trace.trace() as self._trace:
            try:
                answer, used = llm_call.call_llm(
                    self.settings,
                    messages,
                    max_tokens=self.settings.get("max_tokens") or 2000,
                    temperature=0.3,
                    ref=ref,
                    factory=get_provider,
                )
            except llm_call.ProviderCallFailed as exc:
                answer, used, failure = None, None, exc
            else:
                failure = None
        if failure is not None:
            exc = failure
            # Each failure already has its Error Log row with this ref (E.5).
            self._audit(started, exc.ref, failed=exc)
            return {
                "success": False,
                "error_ref": exc.ref,
                "response": llm_call.provider_failed_reply(exc),
            }
        self._audit(started, ref, used=used)
        return {"success": True, "response": answer}

    def _audit(self, started, ref, used=None, failed=None):
        """TASKS-490 A7: one AI Routing Audit Log row per @iot provider call,
        like V2's: provider, model, duration, status and ref; no text (the
        question and the answer are not stored). The DocType has no provider
        or model field, so they are lines of ``error_text``, in the Error
        Log row's form."""
        from raven_ai_agent.api import ai_settings, llm_call, pipeline_v2

        def block(name, status):
            try:
                model = llm_call.requested_model(self.settings, name)
            except Exception:
                model = None
            return f"provider: {name}\nmodel: {model or '-'}\nstatus: {status}"

        if failed is None:
            blocks = [block(used, "ok")]
        else:
            names = ai_settings.providers_in_use(self.settings)
            blocks = [block(n, s) for n, s in zip(names, failed.statuses)]
        pipeline_v2.write_audit_row(
            {
                "request_id": ref,
                "source_channel": self.channel_id,
                "routing_status": "Failed" if failed is not None else "Executed",
                "resolved_intent": "iot",
                "latency_ms": int((time.monotonic() - started) * 1000),
                "error_text": "\n".join(blocks + [f"ref: {ref}"] + self._trace_lines()),
                "reference_doctype": "Raven Message" if self.message_name else None,
                "reference_name": self.message_name,
            }
        )

    def _trace_lines(self):
        """TASKS-502 A7.4: one ``attempt <n>: <cause>`` line per failed
        attempt and ``calls: <n>``, the provider requests sent (the provider
        lines are the blocks above)."""
        t = getattr(self, "_trace", None)
        if t is None:
            return []
        out = [f"attempt {int(n)}: {c}" for n, c in t.failed]
        out.append(f"calls: {int(t.calls)}")
        return out

    def _status(self):
        """The provider configuration @iot uses. No network call."""
        names = self._providers()
        s = "## IoT Bot Status\n\n"
        s += "| Property | Value |\n|----------|-------|\n"
        s += f"| Provider | {names[0] if names else '-'} |\n"
        s += f"| Fallback | {names[1] if len(names) > 1 else '-'} |\n"
        s += "| Settings | AI Agent Settings |\n"
        return {"success": True, "response": s}

    def _system_info(self):
        """Get server system information."""
        try:
            cpu_pct = psutil.cpu_percent(interval=1)
            mem = psutil.virtual_memory()
            disk = psutil.disk_usage("/")
            names = self._providers()
            info = "## VPS System Info\n\n"
            info += "| Metric | Value |\n|--------|-------|\n"
            info += f"| Host | {platform.node()} |\n"
            info += f"| OS | {platform.system()} {platform.release()} |\n"
            info += f"| CPU | {cpu_pct}% ({psutil.cpu_count()} cores) |\n"
            info += f"| RAM | {mem.used // (1024**2)}MB / {mem.total // (1024**2)}MB ({mem.percent}%) |\n"
            info += f"| Disk | {disk.used // (1024**3)}GB / {disk.total // (1024**3)}GB ({disk.percent}%) |\n"
            info += f"| AI provider | {names[0] if names else '-'} |\n"
            return {"success": True, "response": info}
        except Exception as e:
            return {"success": False, "error": f"System info error: {type(e).__name__}"}
