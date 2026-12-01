import json
import os
import time
import uuid
import webbrowser
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, Qt, QThread, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QPalette, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QFileDialog,
    QGridLayout,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QStackedWidget,
    QProgressBar,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

try:
    from PySide6.QtWebEngineCore import (
        QWebEnginePage,
        QWebEngineProfile,
        QWebEngineSettings,
    )
    from PySide6.QtWebEngineWidgets import QWebEngineView
    HAS_WEBENGINE = True
except Exception:
    HAS_WEBENGINE = False

from app.auth import (
    clear_provider_auth_session,
    load_all_provider_auth_sessions,
    load_chat_history,
    load_provider_auth_session,
    load_provider_key,
    load_setting_value,
    mask_api_key,
    open_default_browser_signin,
    save_chat_history,
    save_provider_auth_session,
    save_provider_key,
    save_setting_value,
    strip_qt_webengine_ua,
    validate_api_key_format,
)
from app.browser_launch import open_app_window
from app.plugin_store import (
    install_plugin,
    is_installed as plugin_installed,
    kind_of as plugin_kind,
    skill_body,
    uninstall_plugin,
)
from app.cli_auth import (
    CLI_SPECS,
    LOGIN_ARGV,
    inspect_all_cli_statuses,
    launch_cli_login,
    verify_cli_login,
    inspect_cli_status,
    auto_verify_clis_async,
    install_provider_cli,
    sync_cli_auth_session,
)
from app.local_ai import (
    DetectedRuntime,
    detect_local_runtimes,
    install_ollama_runtime,
    pull_ollama_model,
    start_ollama_daemon,
)
from app.models import (
    CLAUDE_OFFICIAL_SKILLS,
    FONT_OPTIONS,
    LOCAL_AI_CATALOG,
    ChatMessage,
    ModelSpec,
    PROVIDER_PORTALS,
    ProviderId,
    SUPPORTED_MODELS,
    WorkspaceCategory,
)
from app.providers import QuotaExceededError, call_gemini_image, call_provider
from app import perf
from app.router import (
    classify_difficulty,
    build_shared_context_prompt,
    get_cli_models,
    get_supported_models,
    record_latency,
    route_prompt,
    select_optimal_model,
)
from app.theme_m3 import M3_PALETTES, apply_qt_palette, build_m3_qss, get_theme_tokens
from app.token_engine import TokenBudgetManager, estimate_prompt_tokens
from app.ui.widgets import (
    AmbientBackdropWidget,
    AppleToggleSwitch,
    GlassMessageWidget,
    PromptTextEdit,
    attach_glass_shadow,
    fade_in_widget,
)

_SHARED_WEB_PROFILE: Optional["QWebEngineProfile"] = None


def _get_shared_web_profile() -> Optional["QWebEngineProfile"]:
    global _SHARED_WEB_PROFILE
    if not HAS_WEBENGINE:
        return None
    if _SHARED_WEB_PROFILE is None:
        profile_dir = str(Path.home() / ".nexus_m3" / "web_profile")
        os.makedirs(profile_dir, exist_ok=True)
        prof = QWebEngineProfile("NexusM3PersistentProfile")
        prof.setPersistentStoragePath(profile_dir)
        prof.setCachePath(profile_dir)
        prof.setPersistentCookiesPolicy(
            QWebEngineProfile.PersistentCookiesPolicy.AllowPersistentCookies
        )
        default_ua = QWebEngineProfile.defaultProfile().httpUserAgent()
        prof.setHttpUserAgent(strip_qt_webengine_ua(default_ua))

        settings = prof.settings()
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalStorageEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.JavascriptCanOpenWindows, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.FocusOnNavigationEnabled, True)
        settings.setAttribute(QWebEngineSettings.WebAttribute.LocalContentCanAccessRemoteUrls, True)

        _SHARED_WEB_PROFILE = prof

    return _SHARED_WEB_PROFILE


def _create_persistent_web_page(parent: QWidget) -> Optional["QWebEnginePage"]:
    if not HAS_WEBENGINE:
        return None
    profile = _get_shared_web_profile()
    if profile is None:
        return None
    return QWebEnginePage(profile, parent)


def _time_greeting(name: str) -> str:
    clean = name.strip() or "there"
    hr = datetime.now().hour
    if 5 <= hr < 12:
        return f"Good morning, {clean}"
    if 12 <= hr < 17:
        return f"Good afternoon, {clean}"
    if 17 <= hr < 23:
        return f"Good evening, {clean}"
    return f"Hello, {clean}"


class LocalScanWorker(QThread):
    scanned = Signal(object, object)

    def run(self) -> None:
        runtimes, models = detect_local_runtimes()
        self.scanned.emit(runtimes, models)


class LocalInstallWorker(QThread):
    log_line = Signal(str)
    done = Signal(bool, str)

    def __init__(self, action: str, target: str = "") -> None:
        super().__init__()
        self.action = action
        self.target = target

    def run(self) -> None:
        if self.action == "install_ollama":
            ok, msg = install_ollama_runtime(lambda line: self.log_line.emit(line))
            self.done.emit(ok, msg)
        elif self.action == "pull_model":
            ok, msg = pull_ollama_model(self.target, lambda line: self.log_line.emit(line))
            self.done.emit(ok, msg)


class CliInstallWorker(QThread):
    done = Signal(str, bool, str, object)

    def __init__(self, provider: str) -> None:
        super().__init__()
        self.provider = provider

    def run(self) -> None:
        ok, msg, status = install_provider_cli(self.provider)
        self.done.emit(self.provider, ok, msg, status)


class PluginWorker(QThread):
    done = Signal(str, bool, bool, str)

    def __init__(self, sk: object, installing: bool) -> None:
        super().__init__()
        self.sk = sk
        self.installing = installing

    def run(self) -> None:
        sk = self.sk
        ok, msg = (install_plugin(sk) if self.installing else uninstall_plugin(sk))  # type: ignore[arg-type]
        self.done.emit(sk.id, self.installing, ok, msg)  # type: ignore[attr-defined]


class CliVerifyWorker(QThread):
    done = Signal(str, bool, str)

    def __init__(self, provider: str) -> None:
        super().__init__()
        self.provider = provider

    def run(self) -> None:
        ok, msg = verify_cli_login(self.provider)
        self.done.emit(self.provider, ok, msg)


class ChatHistoryItemWidget(QWidget):
    clicked = Signal(str)
    delete_requested = Signal(str)

    def __init__(
        self,
        cid: str,
        title: str,
        badge: str = "",
        time_label: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.cid = cid
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 5, 6, 5)
        row.setSpacing(6)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)
        self.title_lbl = QLabel(title or "New chat")
        self.title_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        text_col.addWidget(self.title_lbl)
        if time_label or badge:
            sub_txt = " · ".join(p for p in (badge, time_label) if p)
            self.badge_lbl = QLabel(sub_txt)
            self.badge_lbl.setObjectName("MutedLabel")
            self.badge_lbl.setStyleSheet("font-size: 10px; font-weight: 500;")
            text_col.addWidget(self.badge_lbl)
        row.addLayout(text_col, 1)

        self.del_btn = QPushButton("×")
        self.del_btn.setObjectName("DeleteChatBtn")
        self.del_btn.setFixedSize(22, 22)
        self.del_btn.setToolTip("Delete chat")
        self.del_btn.setVisible(False)
        self.del_btn.clicked.connect(lambda: self.delete_requested.emit(self.cid))
        row.addWidget(self.del_btn)

    def enterEvent(self, event: object) -> None:
        self.del_btn.setVisible(True)
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self.del_btn.setVisible(False)
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, event: object) -> None:
        self.clicked.emit(self.cid)
        super().mouseReleaseEvent(event)  # type: ignore[arg-type]


class _ProviderCooldown:
    """Remembers providers that just failed (no credit, bad key, outage) so later prompts skip them for a while."""

    HARD = ("429", "quota", "exhaust", "credit", "billing", "insufficient", "limit", "401", "403",
            "api key", "unauthor", "not signed", "missing", "no longer supported", "permission")

    def __init__(self) -> None:
        self._until: Dict[str, float] = {}

    def mark(self, provider: str, error: str) -> None:
        hard = any(k in error.lower() for k in self.HARD)
        self._until[provider] = time.time() + (900 if hard else 90)

    def active(self) -> List[str]:
        now = time.time()
        return [p for p, t in self._until.items() if t > now]

    def clear(self) -> None:
        self._until.clear()


PROVIDER_COOLDOWN = _ProviderCooldown()


class PromptWorker(QThread):
    step_progress = Signal(str)
    partial = Signal(str)
    activity = Signal(str)
    finished_ok = Signal(str, str, str, int, str, str, str, int, object)
    failed_err = Signal(str)

    def cancel(self) -> None:
        self.cancelled = True
        try:
            from app.cli_auth import cancel_oneshots
            from app.cli_session import cancel_all

            cancel_all()
            cancel_oneshots()
        except Exception:
            pass
        try:
            from app.puter_bridge import cancel_all as _puter_cancel

            _puter_cancel()
        except Exception:
            pass

    def __init__(
        self,
        prompt: str,
        history: List[ChatMessage],
        category: WorkspaceCategory,
        api_keys: Dict[ProviderId, str],
        budgets: TokenBudgetManager,
        preferred_model_id: Optional[str],
        auto_route: bool,
        active_skills: List[str],
        attached_files: List[str],
        attached_context: str,
        local_models: List[ModelSpec],
        cli_authenticated: Optional[Dict[str, bool]] = None,
        prefer_cli_auth: bool = False,
        response_style: str = "balanced",
        long_prompt_threshold: int = 15_000,
        memory_enabled: bool = True,
        memory_depth: int = 12,
        memory_facts: Optional[List[str]] = None,
        attached_images: Optional[List[str]] = None,
    ) -> None:
        super().__init__()
        self.cancelled = False
        self._activity_log: List[Dict[str, object]] = []
        self._first_out_ms = 0
        self._t_call0 = time.perf_counter()
        self._t0 = time.perf_counter()
        self.attached_images = attached_images or []
        self.prompt = prompt
        self.history = history
        self.category = category
        self.api_keys = api_keys
        self.budgets = budgets
        self.preferred_model_id = preferred_model_id
        self.auto_route = auto_route
        self.active_skills = active_skills
        self.attached_files = attached_files
        self.attached_context = attached_context
        self.local_models = local_models
        self.cli_authenticated = cli_authenticated or {}
        self.prefer_cli_auth = prefer_cli_auth
        self.response_style = response_style
        self.long_prompt_threshold = long_prompt_threshold
        self.memory_enabled = memory_enabled
        self.memory_depth = memory_depth
        self.memory_facts = memory_facts or []

    def _mark_first_output(self) -> None:
        if self._first_out_ms == 0:
            self._first_out_ms = max(1, int((time.perf_counter() - self._t_call0) * 1000))

    def _emit_partial(self, text: str) -> None:
        self._mark_first_output()
        self.partial.emit(text)

    def _emit_activity(self, line: str) -> None:
        self._mark_first_output()
        if self.cancelled:
            return
        self._activity_log.append({"id": "activity", "label": line, "duration_ms": int((time.perf_counter() - self._t0) * 1000)})
        self.activity.emit(line)

    def run(self) -> None:
        started_at = time.perf_counter()
        perf.start_turn(self.prompt)
        self._t0 = started_at
        steps: List[Dict[str, object]] = []

        configured: Dict[ProviderId, bool] = {
            p: bool(k.strip() or self.cli_authenticated.get(p, False))
            for p, k in self.api_keys.items()
        }
        configured["local"] = len(self.local_models) > 0

        self.step_progress.emit("Analyzing prompt intent and selecting optimal model...")
        override = "auto" if self.auto_route else (self.preferred_model_id or "auto")
        _, _, img_reason, is_image = route_prompt(
            prompt=self.prompt,
            attached_files=self.attached_files,
            attached_context=self.attached_context,
            user_override=override,
            long_prompt_threshold=self.long_prompt_threshold,
        )
        if is_image:
            steps.append({"id": "route", "label": img_reason, "duration_ms": 4})
            self.step_progress.emit("Generating image via Google Gemini...")
            t_gen = time.perf_counter()
            gemini_key = self.api_keys.get("gemini", "").strip()
            try:
                img_b64, caption, tokens = call_gemini_image(gemini_key, self.prompt)
                gen_ms = max(1, int((time.perf_counter() - t_gen) * 1000))
                total_ms = max(1, int((time.perf_counter() - started_at) * 1000))
                steps.append({"id": "image", "label": "Generated image with Gemini", "detail": f"{tokens:,} tokens", "duration_ms": gen_ms})
                self.finished_ok.emit(
                    caption,
                    "gemini-2.5-flash-image",
                    "gemini",
                    tokens,
                    img_reason,
                    img_b64,
                    self.prompt,
                    total_ms,
                    steps,
                )
                return
            except Exception as exc:
                self.failed_err.emit(f"Gemini image generation failed: {exc}")
                return

        excluded: List[ProviderId] = [p for p in PROVIDER_COOLDOWN.active()]
        attempts = 0
        max_attempts = 6
        last_error = ""
        failures: List[str] = []
        handoff_note = ""
        while True:
            model, route_reason = select_optimal_model(
                prompt=self.prompt,
                history=self.history,
                category=self.category,
                configured_providers=configured,
                budgets=self.budgets,
                preferred_model_id=self.preferred_model_id,
                auto_route=self.auto_route,
                exclude_providers=excluded,
                local_models=self.local_models,
                attached_files=self.attached_files,
                attached_context=self.attached_context,
                long_prompt_threshold=self.long_prompt_threshold,
            )
            if not model and attempts == 0 and excluded:
                PROVIDER_COOLDOWN.clear()  # stale cooldowns must never leave us with nothing to try
                excluded = []
                continue
            if not model:
                if failures:
                    self.failed_err.emit("Every available AI failed:\n" + "\n".join(failures))
                else:
                    self.failed_err.emit(route_reason)
                return

            steps.append({"id": "route", "label": route_reason, "duration_ms": 3})

            sys_parts = [
                "You are part of Nexus M3, a unified multi-model workspace where conversation history is shared seamlessly."
            ]
            if handoff_note:
                sys_parts.append(handoff_note)
            if self.response_style == "concise":
                sys_parts.append("Respond concisely and get straight to the answer.")
            elif self.response_style == "detailed":
                sys_parts.append("Provide thorough explanations, edge cases, and examples.")

            if self.memory_enabled and self.memory_facts:
                facts_block = "\n".join(f"- {f}" for f in self.memory_facts)
                sys_parts.append(f"[Persistent User Memory]\n{facts_block}")

            enabled_for_provider = [
                sk
                for sk in CLAUDE_OFFICIAL_SKILLS
                if sk.id in self.active_skills and model.provider in sk.supported_providers
            ]
            for sk in enabled_for_provider:
                body = skill_body(sk.id)
                if body:
                    sys_parts.append(f"[Skill: {sk.name}]\n{body}")
                else:
                    sys_parts.append(sk.system_directive)
            if enabled_for_provider:
                steps.append(
                    {
                        "id": "plugins",
                        "label": f"Applied {', '.join(sk.name for sk in enabled_for_provider)}",
                        "duration_ms": 1,
                    }
                )

            trimmed_history = self.history[-self.memory_depth :] if self.memory_enabled else []
            messages = build_shared_context_prompt(trimmed_history)
            full_prompt = self.prompt
            if self.attached_context:
                full_prompt = f"{self.prompt}\n\n[Attached Files Context]\n{self.attached_context}"
            messages.append({"role": "user", "content": full_prompt})

            perf.mark("routed", f"{model.id} | {route_reason[:100]}")
            self.step_progress.emit(f"Generating response from {model.display_name}...")
            t_call = time.perf_counter()
            self._activity_log = []
            self._first_out_ms = 0
            self._t_call0 = t_call
            try:
                text, tokens = call_provider(
                    model=model,
                    api_key=self.api_keys.get(model.provider, ""),
                    messages=messages,
                    system_instruction="\n".join(sys_parts),
                    prefer_cli=self.prefer_cli_auth,
                    images=self.attached_images,
                    on_delta=self._emit_partial,
                    on_activity=self._emit_activity,
                    fast=classify_difficulty(self.prompt, [], self.attached_context) == "easy" and not self.attached_images,
                )
            except Exception as exc:
                perf.mark("call_provider FAILED", f"{model.id}: {str(exc)[:160]}")
                if self.cancelled:
                    return
                try:
                    from app import usage as _usage

                    _usage.record(model.id, model.provider, len(full_prompt), 0, time.perf_counter() - t_call, False)
                except Exception:
                    pass
                last_error = str(exc).strip().splitlines()[0][:200] if str(exc).strip() else type(exc).__name__
                failures.append(f"• {model.display_name}: {str(exc).strip()[:240] or last_error}")
                PROVIDER_COOLDOWN.mark(model.provider, last_error)
                excluded.append(model.provider)
                attempts += 1
                steps.append(
                    {
                        "id": "failover",
                        "label": f"{model.display_name} unavailable - switching to the next best AI",
                        "detail": last_error,
                        "duration_ms": max(1, int((time.perf_counter() - t_call) * 1000)),
                    }
                )
                handoff_note = (
                    f"[Handoff] {model.display_name} could not answer ({last_error[:80]}). "
                    "You are continuing the same conversation; use the shared history above."
                )
                if attempts >= max_attempts:
                    self.failed_err.emit("Every available AI failed:\n" + "\n".join(failures))
                    return
                self.step_progress.emit(f"{model.display_name} failed - switching to the next best AI...")
                continue

            perf.mark("call_provider done", f"{model.id} {len(text)} chars | reply: {text[:200]!r}")
            call_ms = max(1, int((time.perf_counter() - t_call) * 1000))
            try:
                from app import usage as _usage

                _usage.record(model.id, model.provider, len(full_prompt), len(text), call_ms / 1000.0, True, bool(attempts))
            except Exception:
                pass
            total_ms = max(1, int((time.perf_counter() - started_at) * 1000))
            if len(text) < 1500:  # only short answers say something about speed, long ones are just long
                try:
                    record_latency(model.id, call_ms)
                except Exception:
                    pass
            if self._first_out_ms:
                steps.append({"id": "first", "label": "First output from the AI", "duration_ms": self._first_out_ms})
            steps.extend(self._activity_log[:40])
            steps.append(
                {
                    "id": "generate",
                    "label": f"Generated response from {model.display_name}",
                    "detail": f"{tokens:,} tokens",
                    "duration_ms": call_ms,
                }
            )
            if attempts:
                route_reason = f"{route_reason} (auto-switched after {attempts} failure(s))"
            if self.cancelled:
                return
            self.finished_ok.emit(
                text, model.id, model.provider, tokens, route_reason, "", "", total_ms, steps
            )
            return


class ProviderSignInDialog(QDialog):
    """API-Key-Only & Official CLI sign-in dialog with clipboard auto-detection & paste sign-in."""

    signed_in = Signal(str, dict)

    def __init__(
        self,
        parent: QWidget,
        ai_provider: ProviderId,
        mode: str,
        palette_id: str,
        font_family: str = "plus_jakarta",
    ) -> None:
        super().__init__(parent)
        self.ai_provider: ProviderId = ai_provider
        self.theme_mode = mode
        self.palette_id = palette_id
        self.font_family = font_family
        self.portal = PROVIDER_PORTALS[ai_provider]
        self._cli_worker: Optional[CliInstallWorker] = None
        self._watching_clipboard = False
        self._initial_clip = ""
        self._signed_in_done = False

        self.setWindowTitle(f"Sign in to {self.portal['name']}")
        self.setModal(True)
        self.setFixedWidth(480)
        self.setAutoFillBackground(True)
        self.setStyleSheet(build_m3_qss(mode, palette_id, "medium", font_family))

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(10)

        title = QLabel(f"Sign in to {self.portal['name']}")
        title.setStyleSheet("font-size: 20px; font-weight: 700; letter-spacing: -0.3px;")
        root.addWidget(title)

        sub = QLabel(
            f"Click 'Get API Key' to open {self.portal['name']}, copy your key, and return here — Nexus M3 reads your clipboard, pastes it automatically, and reloads your history."
        )
        sub.setWordWrap(True)
        sub.setObjectName("MutedLabel")
        root.addWidget(sub)

        auth_tabs = QTabWidget()

        # Tab 1: API Key Sign-In + Clipboard Auto-Paste
        api_tab = QWidget()
        api_tab.setObjectName("SettingsSurface")
        al = QVBoxLayout(api_tab)
        al.setContentsMargins(10, 12, 10, 10)
        al.setSpacing(10)

        self.get_key_btn = QPushButton(f"Get {self.portal['name']} API Key & Auto-Detect")
        self.get_key_btn.setObjectName("PrimaryBtn")
        self.get_key_btn.setMinimumHeight(40)
        self.get_key_btn.clicked.connect(self._launch_get_key)
        al.addWidget(self.get_key_btn)

        self.clip_status_lbl = QLabel("Encrypted with your Nexus password, stored only on this computer.")
        self.clip_status_lbl.setWordWrap(True)
        self.clip_status_lbl.setObjectName("MutedLabel")
        al.addWidget(self.clip_status_lbl)

        key_lbl = QLabel("API Key")
        key_lbl.setObjectName("SectionTitle")
        al.addWidget(key_lbl)

        key_row = QHBoxLayout()
        key_row.setSpacing(8)
        self.key_input = QLineEdit()
        self.key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self.key_input.setPlaceholderText(f"Paste {self.portal['name']} API key here...")
        self.key_input.setMinimumHeight(38)
        self.key_input.returnPressed.connect(self._submit_api_key)
        self.key_input.textChanged.connect(self._on_key_text_changed)

        self.toggle_key_btn = QPushButton("Show")
        self.toggle_key_btn.setObjectName("ChipBtn")
        self.toggle_key_btn.setMinimumHeight(38)
        self.toggle_key_btn.clicked.connect(self._toggle_key_visibility)
        key_row.addWidget(self.key_input, 1)
        key_row.addWidget(self.toggle_key_btn)
        al.addLayout(key_row)

        self.error_lbl = QLabel("")
        self.error_lbl.setWordWrap(True)
        self.error_lbl.setStyleSheet("color: #f87171; font-size: 12.5px; font-weight: 600;")
        self.error_lbl.setVisible(False)
        al.addWidget(self.error_lbl)

        self.submit_btn = QPushButton("Save Key & Sign In")
        self.submit_btn.setObjectName("PrimaryBtn")
        self.submit_btn.setMinimumHeight(38)
        self.submit_btn.clicked.connect(self._submit_api_key)
        al.addWidget(self.submit_btn)
        al.addStretch(1)

        auth_tabs.addTab(api_tab, "API Key (Auto-Paste)")

        # Tab 2: Official CLI Authentication
        cli_tab = QWidget()
        cli_tab.setObjectName("SettingsSurface")
        cl = QVBoxLayout(cli_tab)
        cl.setContentsMargins(10, 12, 10, 10)
        cl.setSpacing(10)

        cli_desc = QLabel(
            f"Use the official {self.portal['name']} CLI, sign in once via terminal, and link its session to Nexus M3."
        )
        cli_desc.setWordWrap(True)
        cli_desc.setObjectName("MutedLabel")
        cl.addWidget(cli_desc)

        self.cli_status_lbl = QLabel("Checking CLI status...")
        self.cli_status_lbl.setObjectName("StatusPill")
        cl.addWidget(self.cli_status_lbl)

        spec = CLI_SPECS.get(ai_provider, CLI_SPECS["gemini"])
        cmd_box = QLineEdit(f"{spec['install_command']}  &&  {spec['login_command']}")
        cmd_box.setReadOnly(True)
        cl.addWidget(cmd_box)

        cli_btn_row = QHBoxLayout()
        self.cli_install_btn = QPushButton("Install Official CLI")
        self.cli_install_btn.setObjectName("PrimaryBtn")
        self.cli_install_btn.clicked.connect(self._install_cli)
        copy_cmd_btn = QPushButton("Copy Login Cmd")
        copy_cmd_btn.setObjectName("ChipBtn")
        copy_cmd_btn.clicked.connect(
            lambda: QApplication.clipboard().setText(str(spec["login_command"]))
        )
        self.cli_connect_btn = QPushButton("Connect CLI Session")
        self.cli_connect_btn.setObjectName("ChipBtn")
        self.cli_connect_btn.clicked.connect(self._connect_cli_session)
        cli_btn_row.addWidget(self.cli_install_btn)
        cli_btn_row.addWidget(copy_cmd_btn)
        cli_btn_row.addWidget(self.cli_connect_btn)
        cl.addLayout(cli_btn_row)

        self.cli_msg_lbl = QLabel("")
        self.cli_msg_lbl.setWordWrap(True)
        self.cli_msg_lbl.setObjectName("MutedLabel")
        cl.addWidget(self.cli_msg_lbl)
        cl.addStretch(1)

        auth_tabs.addTab(cli_tab, "Official CLI")
        root.addWidget(auth_tabs, 1)

        footer = QHBoxLayout()
        footer.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setObjectName("ChipBtn")
        cancel_btn.clicked.connect(self.reject)
        footer.addWidget(cancel_btn)
        root.addLayout(footer)

        self._clip_timer = QTimer(self)
        self._clip_timer.setInterval(750)
        self._clip_timer.timeout.connect(self._check_clipboard)
        QApplication.clipboard().dataChanged.connect(self._check_clipboard)

        self._refresh_cli_card()

    def closeEvent(self, event: object) -> None:
        self._clip_timer.stop()
        super().closeEvent(event)  # type: ignore[arg-type]

    def reject(self) -> None:
        self._clip_timer.stop()
        super().reject()

    def _toggle_key_visibility(self) -> None:
        hidden = self.key_input.echoMode() == QLineEdit.EchoMode.Password
        self.key_input.setEchoMode(
            QLineEdit.EchoMode.Normal if hidden else QLineEdit.EchoMode.Password
        )
        self.toggle_key_btn.setText("Hide" if hidden else "Show")

    def _launch_get_key(self) -> None:
        self._initial_clip = QApplication.clipboard().text().strip()
        self._watching_clipboard = True
        self._clip_timer.start()
        self.clip_status_lbl.setText(
            f"Waiting for clipboard... Copy your {self.portal['name']} API key in the browser."
        )
        open_default_browser_signin(self.ai_provider, True)

    def _check_clipboard(self) -> None:
        if not self._watching_clipboard or self._signed_in_done:
            return
        candidate = QApplication.clipboard().text().strip()
        if not candidate or candidate == self._initial_clip:
            return
        ok, _ = validate_api_key_format(self.ai_provider, candidate)
        if ok:
            self._watching_clipboard = False
            self._clip_timer.stop()
            self.key_input.setText(candidate)
            self.clip_status_lbl.setText("Valid API key detected from clipboard — signing in...")
            self._complete_api_signin(candidate)

    def _on_key_text_changed(self, text: str) -> None:
        self.error_lbl.setVisible(False)
        cleaned = text.strip()
        if len(cleaned) >= 24:
            ok, _ = validate_api_key_format(self.ai_provider, cleaned)
            if ok and not self._signed_in_done:
                self._complete_api_signin(cleaned)

    def _submit_api_key(self) -> None:
        self.error_lbl.setVisible(False)
        candidate = self.key_input.text().strip()
        if not candidate:
            clip_candidate = QApplication.clipboard().text().strip()
            ok_clip, _ = validate_api_key_format(self.ai_provider, clip_candidate)
            if ok_clip:
                candidate = clip_candidate
                self.key_input.setText(candidate)
        ok, err = validate_api_key_format(self.ai_provider, candidate)
        if not ok:
            self.error_lbl.setText(err)
            self.error_lbl.setVisible(True)
            return
        self._complete_api_signin(candidate)

    def _complete_api_signin(self, raw_key: str) -> None:
        if self._signed_in_done:
            return
        self._signed_in_done = True
        self._clip_timer.stop()
        save_provider_key(self.ai_provider, raw_key)
        if self.ai_provider == "gemini":
            save_setting_value("signed_in_gemini", "1")
        elif self.ai_provider == "ai_studio":
            save_setting_value("signed_in_ai_studio", "1")
        masked = mask_api_key(raw_key)
        session = {
            "email": masked,
            "label": masked,
            "name": f"{self.portal['name']}",
            "provider": "api_key",
            "ai_provider": self.ai_provider,
        }
        save_provider_auth_session(self.ai_provider, session, token="")
        self.signed_in.emit(self.ai_provider, session)
        self.accept()

    def _refresh_cli_card(self) -> None:
        if self.ai_provider not in CLI_SPECS:
            self.cli_status_lbl.setText("CLI not applicable for Local AI")
            return
        st = inspect_cli_status(self.ai_provider)
        installed = bool(st.get("installed"))
        authed = bool(st.get("authenticated"))
        ver = str(st.get("version") or "")
        if installed and authed:
            self.cli_status_lbl.setText(f"CLI Installed ({ver}) · Authenticated")
            self.cli_status_lbl.setObjectName("StatusPillOk")
        elif installed:
            self.cli_status_lbl.setText(f"CLI Installed ({ver}) · Run login command")
            self.cli_status_lbl.setObjectName("StatusPill")
        else:
            self.cli_status_lbl.setText("Official CLI not installed")
            self.cli_status_lbl.setObjectName("StatusPill")
        self.cli_status_lbl.style().unpolish(self.cli_status_lbl)
        self.cli_status_lbl.style().polish(self.cli_status_lbl)

    def _install_cli(self) -> None:
        self.cli_install_btn.setEnabled(False)
        self.cli_install_btn.setText("Installing...")
        self.cli_msg_lbl.setText("Installing official CLI package safely...")
        self._cli_worker = CliInstallWorker(self.ai_provider)
        self._cli_worker.done.connect(self._on_cli_install_done)
        self._cli_worker.start()

    def _on_cli_install_done(self, _prov: str, ok: bool, msg: str, _st: object) -> None:
        self.cli_install_btn.setEnabled(True)
        self.cli_install_btn.setText("Install Official CLI")
        self.cli_msg_lbl.setText(msg)
        self._refresh_cli_card()

    def _connect_cli_session(self) -> None:
        ok, msg, _ = sync_cli_auth_session(self.ai_provider)
        self.cli_msg_lbl.setText(msg)
        self._refresh_cli_card()
        if ok:
            session = {
                "email": f"{self.ai_provider}-cli@local",
                "name": f"{self.portal['name']} CLI",
                "provider": "cli",
                "ai_provider": self.ai_provider,
            }
            self.signed_in.emit(self.ai_provider, session)
            self.accept()


class SettingsDialog(QDialog):
    def __init__(self, parent: "NexusMainWindow") -> None:
        super().__init__(parent)
        self.parent_win = parent
        parent._settings_dlg = self
        self.setWindowTitle("Settings")
        self.resize(900, 740)
        self.setAutoFillBackground(True)
        self._cli_workers: List[CliInstallWorker] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(24, 22, 24, 20)
        root.setSpacing(14)

        header = QLabel("Settings, API Keys, Memory & Appearance")
        header.setStyleSheet("font-size: 20px; font-weight: 700;")
        root.addWidget(header)

        self.tabs = QTabWidget()

        # --- TAB 1: Accounts & API Keys ---
        acc_scroll = QScrollArea()
        acc_scroll.setWidgetResizable(True)
        self.acc_inner = QWidget()
        self.acc_inner.setObjectName("SettingsSurface")
        acc_layout = QVBoxLayout(self.acc_inner)
        acc_layout.setContentsMargins(6, 6, 6, 6)
        acc_layout.setSpacing(12)


        name_card = QFrame()
        name_card.setObjectName("SubtleCard")
        nl = QHBoxLayout(name_card)
        nl.setContentsMargins(16, 12, 16, 12)
        nl.setSpacing(12)
        name_lbl = QLabel("Your Name")
        name_lbl.setObjectName("SectionTitle")
        self.display_name_input = QLineEdit(load_setting_value("user_display_name", ""))
        self.display_name_input.setPlaceholderText("Enter your name for personalized greetings")
        nl.addWidget(name_lbl)
        nl.addWidget(self.display_name_input, 1)
        acc_layout.addWidget(name_card)

        acc_hint = QLabel(
            "Connect each AI with an API key or with its official CLI (CLI Tools tab). Keys are encrypted with your Nexus password when you are signed in; Nexus never sends your Nexus password or any website password to an AI provider."
        )
        acc_hint.setWordWrap(True)
        acc_hint.setObjectName("MutedLabel")
        acc_layout.addWidget(acc_hint)

        self.key_inputs: Dict[ProviderId, QLineEdit] = {}
        self.status_pills: Dict[ProviderId, QLabel] = {}
        self.signin_btns: Dict[ProviderId, QPushButton] = {}
        self.signout_btns: Dict[ProviderId, QPushButton] = {}

        for pid in ("gemini", "ai_studio", "claude", "chatgpt"):
            portal = PROVIDER_PORTALS[pid]
            pcard = QFrame()
            pcard.setObjectName("SubtleCard")
            playout = QVBoxLayout(pcard)
            playout.setContentsMargins(14, 12, 14, 12)
            playout.setSpacing(8)

            top = QHBoxLayout()
            pname = QLabel(portal["name"])
            pname.setObjectName("SectionTitle")
            top.addWidget(pname)

            pill = QLabel("")
            self.status_pills[pid] = pill
            top.addWidget(pill)
            top.addStretch(1)

            btn_signin = QPushButton("Sign In with API")
            btn_signin.setObjectName("PrimaryBtn")
            btn_signin.clicked.connect(lambda _=False, p=pid: self._open_provider_signin(p))
            self.signin_btns[pid] = btn_signin

            btn_signout = QPushButton("Remove Key")
            btn_signout.setObjectName("ChipBtn")
            btn_signout.clicked.connect(lambda _=False, p=pid: self._sign_out_provider(p))
            self.signout_btns[pid] = btn_signout

            top.addWidget(btn_signin)
            top.addWidget(btn_signout)
            playout.addLayout(top)

            inp = QLineEdit()
            inp.setEchoMode(QLineEdit.EchoMode.Password)
            existing_k = self.parent_win.api_keys.get(pid, "")
            inp.setPlaceholderText(
                f"Saved locally ({mask_api_key(existing_k)}) — paste new key to replace"
                if existing_k
                else f"Paste {portal['name']} API Key directly or click Sign In with API"
            )
            inp.textChanged.connect(lambda _txt, p=pid: self._refresh_provider_badge(p))
            self.key_inputs[pid] = inp
            playout.addWidget(inp)

            self._refresh_provider_badge(pid)
            acc_layout.addWidget(pcard)

        agent_card = QFrame()
        agent_card.setObjectName("SubtleCard")
        agl = QVBoxLayout(agent_card)
        agl.setContentsMargins(16, 12, 16, 12)
        agl.setSpacing(8)
        ag_title = QLabel("What the AI may do while answering")
        ag_title.setObjectName("SectionTitle")
        agl.addWidget(ag_title)
        ag_hint = QLabel(
            "CLI models (Claude CLI, Antigravity, Codex) show live steps while they work: "
            "searching the web, reading files, running commands."
        )
        ag_hint.setWordWrap(True)
        ag_hint.setObjectName("MutedLabel")
        agl.addWidget(ag_hint)
        self.agent_combo = QComboBox()
        for label, val in (
            ("Full agent: run commands, edit files, search the web (like your terminal CLI)", "full"),
            ("Read files + search the web only", "readonly"),
            ("Chat only (fastest)", "off"),
        ):
            self.agent_combo.addItem(label, val)
        cur_mode = load_setting_value("agent_tools", "full") or "full"
        self.agent_combo.setCurrentIndex(max(0, self.agent_combo.findData(cur_mode)))
        self.agent_combo.currentIndexChanged.connect(
            lambda _i: save_setting_value("agent_tools", str(self.agent_combo.currentData()))
        )
        agl.addWidget(self.agent_combo)
        wd_row = QHBoxLayout()
        self.agent_dir = QLineEdit(load_setting_value("agent_workdir", ""))
        self.agent_dir.setPlaceholderText("Folder the AI works in (empty = a private scratch folder)")
        self.agent_dir.editingFinished.connect(lambda: save_setting_value("agent_workdir", self.agent_dir.text().strip()))
        wd_browse = QPushButton("Browse...")
        wd_browse.clicked.connect(self._pick_agent_dir)
        wd_row.addWidget(self.agent_dir, 1)
        wd_row.addWidget(wd_browse)
        agl.addLayout(wd_row)
        acc_layout.addWidget(agent_card)

        sc_card = QFrame()
        sc_card.setObjectName("SubtleCard")
        scl = QHBoxLayout(sc_card)
        scl.setContentsMargins(16, 12, 16, 12)
        sc_lbl = QLabel("Shortcuts\nAdds Nexus to your desktop and to the Start menu / app launcher (packaged app only).")
        sc_lbl.setWordWrap(True)
        sc_btn = QPushButton("Create shortcuts")
        self.shortcut_msg = QLabel("")
        self.shortcut_msg.setObjectName("MutedLabel")

        def _make_shortcuts() -> None:
            from app import shortcuts

            if shortcuts.packaged_target() is None:
                self.shortcut_msg.setText("Shortcuts are created by the packaged .exe / AppImage, not when running from source.")
                return
            self.parent_win._ensure_shortcuts(True)
            self.shortcut_msg.setText("Done. Look on your desktop and in the Start menu / app launcher.")

        sc_btn.clicked.connect(_make_shortcuts)
        scl.addWidget(sc_lbl, 1)
        scl.addWidget(sc_btn)
        acc_layout.addWidget(sc_card)
        acc_layout.addWidget(self.shortcut_msg)

        acc_layout.addStretch(1)
        acc_scroll.setWidget(self.acc_inner)
        self.tabs.addTab(acc_scroll, "Accounts, Keys & Agent")

        # --- TAB 2: CLI Tools & Auth ---
        cli_scroll = QScrollArea()
        cli_scroll.setWidgetResizable(True)
        self.cli_tab = QWidget()
        self.cli_tab.setObjectName("SettingsSurface")
        cli_layout = QVBoxLayout(self.cli_tab)
        cli_layout.setContentsMargins(10, 10, 10, 10)
        cli_layout.setSpacing(12)

        cli_hdr = QLabel(
            "Official command-line tools that sign in with your account (no API key). Press Sign in, finish the login in your browser, then Verify."
        )
        cli_hdr.setWordWrap(True)
        cli_hdr.setObjectName("MutedLabel")
        cli_layout.addWidget(cli_hdr)

        how = QFrame()
        how.setObjectName("SubtleCard")
        hl = QVBoxLayout(how)
        hl.setContentsMargins(16, 12, 16, 12)
        hl.setSpacing(6)
        how_title = QLabel("How to sign in (once per computer)")
        how_title.setObjectName("SectionTitle")
        hl.addWidget(how_title)
        how_text = QLabel(
            "<b>1. Install.</b> Press <i>Install CLI</i> on the CLI you want. Claude and Codex need Node.js "
            "(nodejs.org); Antigravity installs with its own script.<br>"
            "<b>2. Sign in.</b> Press <i>Sign in</i>. A terminal opens and runs the CLI's own login "
            "(<code>claude auth login</code>, <code>codex login</code> or <code>agy</code>). Finish the sign-in in the browser "
            "page it opens, using your own account. Nexus never sees your password.<br>"
            "<b>3. Verify.</b> Come back and press <i>Verify</i>. Nexus sends one tiny test message. Only CLIs that pass "
            "show up in the model picker, so you only ever see models that are ready to answer.<br><br>"
            "<b>Windows:</b> Nexus opens a Command Prompt window for the login. If nothing opens, open Command Prompt or "
            "PowerShell yourself, press <i>Copy Login Cmd</i>, paste it with right-click and press Enter. If Windows says the "
            "command is not recognized right after installing Node.js, restart Nexus so it picks up the new PATH.<br>"
            "<b>Linux:</b> Nexus opens your terminal (kitty, konsole, gnome-terminal, xterm...). If none opens, start a terminal "
            "yourself, press <i>Copy Login Cmd</i>, paste it with Ctrl+Shift+V and press Enter. Close it when it says the "
            "sign-in finished.<br><br>"
            "No CLI? You can skip all this: sign in to Puter in the Puter tab instead."
        )
        how_text.setWordWrap(True)
        how_text.setTextFormat(Qt.TextFormat.RichText)
        hl.addWidget(how_text)
        cli_layout.addWidget(how)

        self.cli_pills: Dict[str, QLabel] = {}
        self.cli_install_btns: Dict[str, QPushButton] = {}
        self.cli_msg_labels: Dict[str, QLabel] = {}

        for pid in ("claude", "antigravity", "chatgpt"):
            spec = CLI_SPECS[pid]
            portal = PROVIDER_PORTALS.get(pid) or {"name": str(spec.get("display") or pid)}  # type: ignore[arg-type]
            card = QFrame()
            card.setObjectName("SubtleCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(14, 12, 14, 12)
            cl.setSpacing(8)

            row = QHBoxLayout()
            lbl = QLabel(f"{portal['name']} ({spec['binary']})")
            lbl.setObjectName("SectionTitle")
            row.addWidget(lbl)

            pill = QLabel("")
            self.cli_pills[pid] = pill
            row.addWidget(pill)
            row.addStretch(1)

            inst_btn = QPushButton("Install CLI")
            inst_btn.setObjectName("PrimaryBtn")
            inst_btn.clicked.connect(lambda _=False, p=pid: self._install_cli_from_tab(p))
            self.cli_install_btns[pid] = inst_btn
            row.addWidget(inst_btn)

            copy_btn = QPushButton("Copy Login Cmd")
            copy_btn.setObjectName("ChipBtn")
            copy_btn.clicked.connect(
                lambda _=False, cmd=str(spec["login_command"]): QApplication.clipboard().setText(cmd)
            )
            row.addWidget(copy_btn)

            if pid in LOGIN_ARGV:
                signin_btn = QPushButton("Sign in")
                signin_btn.setObjectName("PrimaryBtn")
                signin_btn.setToolTip("Opens the official sign-in (Google, email or account) - no API key needed")
                signin_btn.clicked.connect(lambda _=False, p=pid: self._signin_cli_from_tab(p))
                row.addWidget(signin_btn)
                verify_btn = QPushButton("Verify")
                verify_btn.setObjectName("ChipBtn")
                verify_btn.clicked.connect(lambda _=False, p=pid: self._verify_cli_from_tab(p))
                row.addWidget(verify_btn)
            else:
                link_btn = QPushButton("Connect CLI")
                link_btn.setObjectName("ChipBtn")
                link_btn.clicked.connect(lambda _=False, p=pid: self._link_cli_from_tab(p))
                row.addWidget(link_btn)

            cl.addLayout(row)

            msg_lbl = QLabel(f"Command: {spec['install_command']}  ·  Login: {spec['login_command']}")
            msg_lbl.setObjectName("MutedLabel")
            msg_lbl.setWordWrap(True)
            self.cli_msg_labels[pid] = msg_lbl
            cl.addWidget(msg_lbl)

            cli_layout.addWidget(card)
            self._refresh_cli_row(pid)

        cli_layout.addStretch(1)
        cli_scroll.setWidget(self.cli_tab)
        self.tabs.addTab(cli_scroll, "CLI Tools & Auth")

        # --- TAB: Puter (ChatGPT / Claude / Gemini with no API key and no CLI) ---
        pu_scroll = QScrollArea()
        pu_scroll.setWidgetResizable(True)
        pu_tab = QWidget()
        pu_tab.setObjectName("SettingsSurface")
        pul = QVBoxLayout(pu_tab)
        pul.setContentsMargins(10, 10, 10, 10)
        pul.setSpacing(12)
        pu_hdr = QLabel(
            "Puter gives you ChatGPT, Claude and Gemini models through your own free Puter account: no API key and no CLI. "
            "Sign in once in the Puter window. Nexus never sees your password. Usage counts against your Puter account; "
            "limits and model names are set by Puter."
        )
        pu_hdr.setWordWrap(True)
        pu_hdr.setObjectName("MutedLabel")
        pul.addWidget(pu_hdr)
        pu_card = QFrame()
        pu_card.setObjectName("SubtleCard")
        pcl = QVBoxLayout(pu_card)
        pcl.setContentsMargins(14, 12, 14, 12)
        pcl.setSpacing(8)
        prow = QHBoxLayout()
        pt = QLabel("Puter account")
        pt.setObjectName("SectionTitle")
        prow.addWidget(pt)
        self.puter_pill = QLabel("")
        prow.addWidget(self.puter_pill)
        prow.addStretch(1)
        self.puter_signin_btn = QPushButton("Sign in to Puter")
        self.puter_signin_btn.setObjectName("PrimaryBtn")
        self.puter_signin_btn.clicked.connect(self._puter_sign_in)
        prow.addWidget(self.puter_signin_btn)
        self.puter_signout_btn = QPushButton("Sign out")
        self.puter_signout_btn.setObjectName("ChipBtn")
        self.puter_signout_btn.clicked.connect(self._puter_sign_out)
        prow.addWidget(self.puter_signout_btn)
        refresh_btn = QPushButton("Refresh models")
        refresh_btn.setObjectName("ChipBtn")
        refresh_btn.clicked.connect(self._puter_refresh)
        prow.addWidget(refresh_btn)
        pcl.addLayout(prow)
        self.puter_models_lbl = QLabel("")
        self.puter_models_lbl.setWordWrap(True)
        self.puter_models_lbl.setObjectName("MutedLabel")
        pcl.addWidget(self.puter_models_lbl)
        pul.addWidget(pu_card)
        pul.addStretch(1)
        pu_scroll.setWidget(pu_tab)
        self.tabs.addTab(pu_scroll, "Puter")
        self._refresh_puter_ui()

        # --- TAB: Usage (CLI, Puter, API and local, counted by Nexus) ---
        us_scroll = QScrollArea()
        us_scroll.setWidgetResizable(True)
        self.usage_tab = QWidget()
        self.usage_tab.setObjectName("SettingsSurface")
        self.usage_layout = QVBoxLayout(self.usage_tab)
        self.usage_layout.setContentsMargins(10, 10, 10, 10)
        self.usage_layout.setSpacing(12)
        us_scroll.setWidget(self.usage_tab)
        self._usage_tab_index = self.tabs.addTab(us_scroll, "Usage")
        self.tabs.currentChanged.connect(lambda i: self._refresh_usage_ui() if i == self._usage_tab_index else None)

        # --- TAB 3: Plugins & REA ---
        plugins_scroll = QScrollArea()
        plugins_scroll.setWidgetResizable(True)
        self.plugins_tab = QWidget()
        self.plugins_tab.setObjectName("SettingsSurface")
        pl_layout = QVBoxLayout(self.plugins_tab)
        pl_layout.setContentsMargins(14, 14, 14, 14)
        pl_layout.setSpacing(10)

        pl_note = QLabel(
            "REA (Reverse Engineer Everything) is available strictly for Gemini and Claude. Official Claude Desktop MCP Plugins & Core Skills apply strictly to Claude."
        )
        pl_note.setWordWrap(True)
        pl_note.setObjectName("MutedLabel")
        pl_layout.addWidget(pl_note)

        t_accent = get_theme_tokens(self.parent_win.theme_mode, self.parent_win.palette_id)["primary"]
        self.plugin_switches: Dict[str, AppleToggleSwitch] = {}
        for sk in CLAUDE_OFFICIAL_SKILLS:
            card = QFrame()
            card.setObjectName("SubtleCard")
            row = QHBoxLayout(card)
            row.setContentsMargins(14, 10, 14, 10)
            info = QVBoxLayout()
            scope = "Claude + Gemini" if "gemini" in sk.supported_providers else "Claude Only"
            kind = "GitHub Plugin" if sk.id == "rea_github" else ("MCP Plugin" if sk.is_plugin else "Claude Skill")
            t_lbl = QLabel(f"{sk.name}  ·  {kind} ({scope})")
            t_lbl.setObjectName("SectionTitle")
            d_lbl = QLabel(sk.description)
            d_lbl.setWordWrap(True)
            d_lbl.setObjectName("MutedLabel")
            info.addWidget(t_lbl)
            info.addWidget(d_lbl)
            row.addLayout(info, 1)
            sw = AppleToggleSwitch(sk.id in self.parent_win.active_skills, t_accent)
            self.plugin_switches[sk.id] = sw
            row.addWidget(sw)
            pl_layout.addWidget(card)

        pl_layout.addStretch(1)
        plugins_scroll.setWidget(self.plugins_tab)
        self.tabs.addTab(plugins_scroll, "Plugins")

        # --- TAB 4: Memory ---
        mem_scroll = QScrollArea()
        mem_scroll.setWidgetResizable(True)
        self.mem_tab = QWidget()
        self.mem_tab.setObjectName("SettingsSurface")
        ml = QVBoxLayout(self.mem_tab)
        ml.setContentsMargins(16, 16, 16, 16)
        ml.setSpacing(12)

        mem_toggle_row = QHBoxLayout()
        mem_toggle_row.addWidget(QLabel("Enable Persistent Cross-AI Memory"), 1)
        self.memory_enabled_sw = AppleToggleSwitch(self.parent_win.memory_enabled, t_accent)
        mem_toggle_row.addWidget(self.memory_enabled_sw)
        ml.addLayout(mem_toggle_row)

        depth_row = QHBoxLayout()
        depth_row.addWidget(QLabel("Conversation Memory Turn Depth"), 1)
        self.memory_depth_combo = QComboBox()
        for d in (6, 12, 24, 40):
            self.memory_depth_combo.addItem(f"Last {d} messages", d)
        d_idx = self.memory_depth_combo.findData(self.parent_win.memory_depth)
        if d_idx >= 0:
            self.memory_depth_combo.setCurrentIndex(d_idx)
        self.memory_depth_combo.setMinimumWidth(180)
        depth_row.addWidget(self.memory_depth_combo)
        ml.addLayout(depth_row)

        facts_lbl = QLabel("Saved Memory Facts (shared across all AI chats)")
        facts_lbl.setObjectName("SectionTitle")
        ml.addWidget(facts_lbl)

        add_fact_row = QHBoxLayout()
        self.new_fact_input = QLineEdit()
        self.new_fact_input.setPlaceholderText("Add a preference or fact (e.g. 'Prefer TypeScript + concise code answers')...")
        self.new_fact_input.returnPressed.connect(self._add_memory_fact)
        add_fact_btn = QPushButton("Add Memory")
        add_fact_btn.setObjectName("PrimaryBtn")
        add_fact_btn.clicked.connect(self._add_memory_fact)
        add_fact_row.addWidget(self.new_fact_input, 1)
        add_fact_row.addWidget(add_fact_btn)
        ml.addLayout(add_fact_row)

        self.memory_list = QListWidget()
        self.memory_list.setMinimumHeight(180)
        for fact in self.parent_win.memory_facts:
            self.memory_list.addItem(fact)
        ml.addWidget(self.memory_list, 1)

        fact_actions = QHBoxLayout()
        rem_fact_btn = QPushButton("Remove Selected")
        rem_fact_btn.setObjectName("ChipBtn")
        rem_fact_btn.clicked.connect(self._remove_selected_memory)
        clr_fact_btn = QPushButton("Clear All Memory")
        clr_fact_btn.setObjectName("ChipBtn")
        clr_fact_btn.clicked.connect(lambda: self.memory_list.clear())
        fact_actions.addWidget(rem_fact_btn)
        fact_actions.addWidget(clr_fact_btn)
        fact_actions.addStretch(1)
        ml.addLayout(fact_actions)

        mem_scroll.setWidget(self.mem_tab)
        self.tabs.addTab(mem_scroll, "Memory")

        # --- TAB 5: Appearance & Fonts ---
        self.theme_tab = QWidget()
        self.theme_tab.setObjectName("SettingsSurface")
        theme_layout = QVBoxLayout(self.theme_tab)
        theme_layout.setContentsMargins(16, 16, 16, 16)
        theme_layout.setSpacing(14)

        mode_row = QHBoxLayout()
        mode_lbl = QLabel("Appearance Mode")
        mode_lbl.setObjectName("SectionTitle")
        mode_row.addWidget(mode_lbl)
        mode_row.addStretch(1)
        self.mode_combo = QComboBox()
        self.mode_combo.addItems(["light", "dark"])
        self.mode_combo.setCurrentText(self.parent_win.theme_mode)
        self.mode_combo.setMinimumWidth(200)
        self.mode_combo.currentTextChanged.connect(self._preview_theme)
        mode_row.addWidget(self.mode_combo)
        theme_layout.addLayout(mode_row)

        pal_row = QHBoxLayout()
        pal_lbl = QLabel("Color Palette")
        pal_lbl.setObjectName("SectionTitle")
        pal_row.addWidget(pal_lbl)
        pal_row.addStretch(1)
        self.palette_combo = QComboBox()
        self.palette_combo.setMinimumWidth(200)
        for pid, pal in M3_PALETTES.items():
            self.palette_combo.addItem(pal.name, pid)
        idx = self.palette_combo.findData(self.parent_win.palette_id)
        if idx >= 0:
            self.palette_combo.setCurrentIndex(idx)
        self.palette_combo.currentIndexChanged.connect(self._preview_theme)
        pal_row.addWidget(self.palette_combo)
        theme_layout.addLayout(pal_row)

        ff_row = QHBoxLayout()
        ff_lbl = QLabel("Font Family")
        ff_lbl.setObjectName("SectionTitle")
        ff_row.addWidget(ff_lbl)
        ff_row.addStretch(1)
        self.font_family_combo = QComboBox()
        self.font_family_combo.setMinimumWidth(200)
        for fopt in FONT_OPTIONS:
            self.font_family_combo.addItem(f"{fopt.label} — {fopt.description}", fopt.id)
        ff_idx = self.font_family_combo.findData(self.parent_win.font_family)
        if ff_idx >= 0:
            self.font_family_combo.setCurrentIndex(ff_idx)
        self.font_family_combo.currentIndexChanged.connect(self._preview_theme)
        ff_row.addWidget(self.font_family_combo)
        theme_layout.addLayout(ff_row)

        fs_row = QHBoxLayout()
        fs_lbl = QLabel("Message Font Size")
        fs_lbl.setObjectName("SectionTitle")
        fs_row.addWidget(fs_lbl)
        fs_row.addStretch(1)
        self.font_size_combo = QComboBox()
        self.font_size_combo.addItems(["small", "medium", "large"])
        self.font_size_combo.setCurrentText(self.parent_win.font_size)
        self.font_size_combo.setMinimumWidth(200)
        fs_row.addWidget(self.font_size_combo)
        theme_layout.addLayout(fs_row)

        def_cat_row = QHBoxLayout()
        def_cat_lbl = QLabel("Default Startup Workspace")
        def_cat_lbl.setObjectName("SectionTitle")
        def_cat_row.addWidget(def_cat_lbl)
        def_cat_row.addStretch(1)
        self.default_cat_combo = QComboBox()
        self.default_cat_combo.addItem("Chat", "chat")
        self.default_cat_combo.addItem("Google AI Studio", "ai_studio")
        self.default_cat_combo.addItem("Local AI", "local_ai")
        self.default_cat_combo.addItem("Plugins", "plugins")
        dc_idx = self.default_cat_combo.findData(self.parent_win.default_category)
        if dc_idx >= 0:
            self.default_cat_combo.setCurrentIndex(dc_idx)
        self.default_cat_combo.setMinimumWidth(200)
        def_cat_row.addWidget(self.default_cat_combo)
        theme_layout.addLayout(def_cat_row)

        note = QLabel(
            "Light/Dark modes, palettes, fonts, and ambient backdrop gradients preview live across the app."
        )
        note.setWordWrap(True)
        note.setObjectName("MutedLabel")
        theme_layout.addWidget(note)
        theme_layout.addStretch(1)
        self.tabs.addTab(self.theme_tab, "Appearance & Fonts")

        # --- TAB 6: Preferences ---
        route_scroll = QScrollArea()
        route_scroll.setWidgetResizable(True)
        self.route_tab = QWidget()
        self.route_tab.setObjectName("SettingsSurface")
        route_layout = QVBoxLayout(self.route_tab)
        route_layout.setContentsMargins(16, 16, 16, 16)
        route_layout.setSpacing(12)

        self.auto_route_sw = AppleToggleSwitch(self.parent_win.auto_route, t_accent)
        self.send_on_enter_sw = AppleToggleSwitch(self.parent_win.send_on_enter, t_accent)
        self.show_route_badges_sw = AppleToggleSwitch(self.parent_win.show_route_badges, t_accent)
        self.prefer_cli_sw = AppleToggleSwitch(self.parent_win.prefer_cli_auth, t_accent)

        for label_text, sw in [
            ("Automatically route prompts to optimal AI (Claude / Gemini / ChatGPT)", self.auto_route_sw),
            ("Show 'Auto-routed to [Model]' explanation badges on responses", self.show_route_badges_sw),
            ("Press Enter to send prompt (Shift+Enter for newline)", self.send_on_enter_sw),
            ("Prefer authenticated official CLIs when available", self.prefer_cli_sw),
        ]:
            row = QHBoxLayout()
            lbl = QLabel(label_text)
            lbl.setWordWrap(True)
            row.addWidget(lbl, 1)
            row.addWidget(sw)
            route_layout.addLayout(row)

        style_row = QHBoxLayout()
        style_row.addWidget(QLabel("Response Detail Style"), 1)
        self.response_style_combo = QComboBox()
        self.response_style_combo.addItems(["concise", "balanced", "detailed"])
        self.response_style_combo.setCurrentText(self.parent_win.response_style)
        self.response_style_combo.setMinimumWidth(140)
        style_row.addWidget(self.response_style_combo)
        route_layout.addLayout(style_row)

        thresh_row = QHBoxLayout()
        thresh_row.addWidget(QLabel("Long-Prompt Gemini Threshold (chars)"), 1)
        self.long_prompt_spin = QSpinBox()
        self.long_prompt_spin.setRange(2_000, 100_000)
        self.long_prompt_spin.setSingleStep(1_000)
        self.long_prompt_spin.setValue(self.parent_win.long_prompt_threshold)
        self.long_prompt_spin.setMinimumWidth(140)
        thresh_row.addWidget(self.long_prompt_spin)
        route_layout.addLayout(thresh_row)

        btns_row = QHBoxLayout()
        reset_prefs_btn = QPushButton("Reset UI Preferences")
        reset_prefs_btn.clicked.connect(self._reset_preferences)
        btns_row.addWidget(reset_prefs_btn)
        btns_row.addStretch(1)
        route_layout.addLayout(btns_row)

        route_layout.addStretch(1)
        route_scroll.setWidget(self.route_tab)
        self.tabs.addTab(route_scroll, "Preferences")

        root.addWidget(self.tabs, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Done")
        save_btn.setObjectName("PrimaryBtn")
        save_btn.clicked.connect(self._save)
        actions.addWidget(cancel_btn)
        actions.addWidget(save_btn)
        root.addLayout(actions)

        self._apply_dialog_theme(self.parent_win.theme_mode, self.parent_win.palette_id)

    def _add_memory_fact(self) -> None:
        txt = self.new_fact_input.text().strip()
        if not txt:
            return
        self.memory_list.addItem(txt)
        self.new_fact_input.clear()

    def _remove_selected_memory(self) -> None:
        row = self.memory_list.currentRow()
        if row >= 0:
            self.memory_list.takeItem(row)

    def _apply_dialog_theme(self, mode: str, palette_id: str) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_qt_palette(app, mode, palette_id)
        ff = self.font_family_combo.currentData() if hasattr(self, "font_family_combo") else self.parent_win.font_family
        qss = build_m3_qss(mode, palette_id, self.parent_win.font_size, str(ff or "plus_jakarta"))
        self.setStyleSheet(qss)
        for surface in (self.acc_inner, self.cli_tab, self.plugins_tab, self.mem_tab, self.theme_tab, self.route_tab):
            surface.setAutoFillBackground(True)

    def _preview_theme(self) -> None:
        mode = self.mode_combo.currentText()
        pal = self.palette_combo.currentData() or "ocean"
        ff = str(self.font_family_combo.currentData() or "plus_jakarta")
        self.parent_win.theme_mode = mode
        self.parent_win.palette_id = pal
        self.parent_win.font_family = ff
        self.parent_win.apply_theme()
        self._apply_dialog_theme(mode, pal)

    def _refresh_cli_row(self, provider: str) -> None:
        pill = self.cli_pills.get(provider)
        if not pill:
            return
        st = inspect_cli_status(provider)
        installed = bool(st.get("installed"))
        authed = bool(st.get("authenticated"))
        ver = str(st.get("version") or "")
        if installed and authed:
            pill.setText(f"CLI Ready ({ver})")
            pill.setObjectName("StatusPillOk")
        elif installed:
            pill.setText(f"Installed ({ver})")
            pill.setObjectName("StatusPill")
        else:
            pill.setText("Not Installed")
            pill.setObjectName("StatusPill")
        pill.style().unpolish(pill)
        pill.style().polish(pill)

    def _install_cli_from_tab(self, provider: str) -> None:
        btn = self.cli_install_btns[provider]
        btn.setEnabled(False)
        btn.setText("Installing...")
        self.cli_msg_labels[provider].setText("Installing official CLI into ~/.nexus_cli...")
        worker = CliInstallWorker(provider)
        worker.done.connect(self._on_cli_tab_install_done)
        self._cli_workers.append(worker)
        worker.start()

    def _on_cli_tab_install_done(self, provider: str, ok: bool, msg: str, _st: object) -> None:
        btn = self.cli_install_btns.get(provider)
        if btn:
            btn.setEnabled(True)
            btn.setText("Install CLI")
        lbl = self.cli_msg_labels.get(provider)
        if lbl:
            lbl.setText(msg)
        self._refresh_cli_row(provider)
        if ok and getattr(self, "_pending_signin", "") == provider:
            self._pending_signin = ""
            ok2, msg2 = launch_cli_login(provider)
            if lbl:
                lbl.setText(msg2)

    def _signin_cli_from_tab(self, provider: str) -> None:
        st = inspect_cli_status(provider, fresh=True)
        if not st.get("installed"):
            self.cli_msg_labels[provider].setText("Installing the CLI first, then the sign-in window opens...")
            self._install_cli_from_tab(provider)
            self._pending_signin = provider
            return
        ok, msg = launch_cli_login(provider)
        self.cli_msg_labels[provider].setText(msg)

    def _verify_cli_from_tab(self, provider: str) -> None:
        self.cli_msg_labels[provider].setText("Checking sign-in (sends one tiny test message)...")
        worker = CliVerifyWorker(provider)
        self._cli_workers.append(worker)  # type: ignore[arg-type]
        worker.done.connect(self._on_cli_verified)
        worker.start()

    def _on_cli_verified(self, provider: str, ok: bool, msg: str) -> None:
        lbl = self.cli_msg_labels.get(provider)
        if lbl:
            lbl.setText(msg)
        self._refresh_cli_row(provider)
        self.parent_win.refresh_cli_statuses()
        self.parent_win.refresh_model_selector()

    def _link_cli_from_tab(self, provider: str) -> None:
        ok, msg, _ = sync_cli_auth_session(provider)
        self.cli_msg_labels[provider].setText(msg)
        self._refresh_cli_row(provider)
        self.parent_win.refresh_cli_statuses()
        if ok:
            self._refresh_provider_badge(provider)  # type: ignore[arg-type]

    def _refresh_provider_badge(self, provider: ProviderId) -> None:
        pill = self.status_pills.get(provider)
        if not pill:
            return
        sess = load_provider_auth_session(provider)
        has_saved_key = bool(self.parent_win.api_keys.get(provider, "").strip())
        has_typed_key = bool(self.key_inputs[provider].text().strip())
        if sess:
            label = str(sess.get("label") or sess.get("email") or "API Connected")
            text = f"Connected · {label}"
            is_ok = True
        elif has_saved_key or has_typed_key:
            masked = mask_api_key(self.key_inputs[provider].text().strip() or self.parent_win.api_keys.get(provider, ""))
            text = f"API Key Active ({masked})"
            is_ok = True
        else:
            text = "Not connected"
            is_ok = False

        pill.setText(text)
        pill.setObjectName("StatusPillOk" if is_ok else "StatusPill")
        pill.style().unpolish(pill)
        pill.style().polish(pill)

        signin_btn = self.signin_btns.get(provider)
        if signin_btn:
            signin_btn.setText("Update API Key" if is_ok else "Sign In with API")
        signout_btn = self.signout_btns.get(provider)
        if signout_btn:
            signout_btn.setVisible(is_ok)

    def _open_provider_signin(self, provider: ProviderId) -> None:
        dlg = ProviderSignInDialog(
            parent=self,
            ai_provider=provider,
            mode=self.mode_combo.currentText(),
            palette_id=self.palette_combo.currentData() or "ocean",
            font_family=str(self.font_family_combo.currentData() or "plus_jakarta"),
        )
        dlg.signed_in.connect(lambda p, sess: self._on_provider_signed_in(p, sess))
        dlg.exec()

    def _on_provider_signed_in(self, provider: str, session: dict) -> None:
        self.parent_win.api_keys[provider] = load_provider_key(provider)  # type: ignore[index]
        self.parent_win.provider_sessions = load_all_provider_auth_sessions()
        self.parent_win.refresh_cli_statuses()
        self.parent_win.reload_persisted_chats()
        if not self.display_name_input.text().strip() and session.get("name"):
            self.display_name_input.setText(str(session["name"]))
            self.parent_win.user_display_name = str(session["name"])
        self._refresh_provider_badge(provider)  # type: ignore[arg-type]
        if provider in self.cli_pills:
            self._refresh_cli_row(provider)
        self.parent_win.update_account_pill()
        self.parent_win.refresh_model_selector()

    def _pick_agent_dir(self) -> None:
        d = QFileDialog.getExistingDirectory(self, "Choose the folder the AI may read", self.agent_dir.text() or str(Path.home()))
        if d:
            self.agent_dir.setText(d)
            save_setting_value("agent_workdir", d)

    def _sign_out(self) -> None:
        from app import accounts as _accounts
        from app.auth import active_user_id as _active_uid
        try:
            self.parent_win._save_chats()
        except Exception:
            pass
        _accounts.forget_remembered(_active_uid())
        from app.auth import clear_active_user
        clear_active_user()
        self.parent_win.relaunch_requested = True
        self.accept()
        self.parent_win.close()

    def _refresh_usage_ui(self) -> None:
        from app import usage as U

        lay = self.usage_layout
        while lay.count():
            it = lay.takeAt(0)
            w = it.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()

        def card() -> "tuple[QFrame, QVBoxLayout]":
            f = QFrame()
            f.setObjectName("SubtleCard")
            l = QVBoxLayout(f)
            l.setContentsMargins(14, 12, 14, 12)
            l.setSpacing(6)
            return f, l

        hdr = QLabel(
            "Counted by Nexus on this computer. Token numbers are estimates (characters / 4). The CLIs, API providers and "
            "Puter do not tell Nexus their remaining limits: check their own dashboards for the real balance."
        )
        hdr.setWordWrap(True)
        hdr.setObjectName("MutedLabel")
        lay.addWidget(hdr)

        row = QHBoxLayout()
        for title, s in (("Today", U.summary(1)), ("Last 7 days", U.summary(7)), ("This month", U.month_summary())):
            f, l = card()
            t = QLabel(title)
            t.setObjectName("MutedLabel")
            big = QLabel(f"{int(s['n']):,} requests")
            big.setObjectName("SectionTitle")
            sub = QLabel(f"≈{int(s['tokens']):,} tokens · avg {s['avg']:.1f}s · {int(s['fail'])} failed")
            sub.setObjectName("MutedLabel")
            sub.setWordWrap(True)
            l.addWidget(t); l.addWidget(big); l.addWidget(sub)
            row.addWidget(f, 1)
        holder = QWidget()
        holder.setLayout(row)
        lay.addWidget(holder)

        days = U.per_day(14)
        f, l = card()
        t = QLabel("Requests per day (last 14 days)")
        t.setObjectName("SectionTitle")
        l.addWidget(t)
        peak = max([n for _, n in days] + [1])
        bars = QHBoxLayout()
        bars.setSpacing(4)
        for d, n in days:
            col = QVBoxLayout()
            col.setSpacing(2)
            bar = QFrame()
            bar.setFixedHeight(max(3, int(70 * n / peak)))
            bar.setStyleSheet("background: palette(highlight); border-radius: 3px;")
            col.addStretch(1)
            col.addWidget(bar)
            lbl = QLabel(d[8:])
            lbl.setObjectName("MutedLabel")
            lbl.setAlignment(Qt.AlignmentFlag.AlignHCenter)
            lbl.setToolTip(f"{d}: {n} request(s)")
            col.addWidget(lbl)
            w = QWidget()
            w.setLayout(col)
            w.setFixedHeight(100)
            bars.addWidget(w, 1)
        bh = QWidget()
        bh.setLayout(bars)
        l.addWidget(bh)
        lay.addWidget(f)

        models = U.by_model(30)
        titles = {"CLI": "CLI  (Claude, Antigravity, Codex)", "Puter": "Puter  (no key needed)", "API": "API keys", "Local": "Local (offline)"}
        total_all = sum(m["n"] for g in models.values() for m in g) or 1
        any_row = False
        for g in U.GROUPS:
            items = models.get(g, [])
            f, l = card()
            gn = sum(m["n"] for m in items)
            gt = QLabel(f"{titles[g]}  ·  {gn} requests in 30 days")
            gt.setObjectName("SectionTitle")
            l.addWidget(gt)
            if not items:
                none = QLabel("No use yet.")
                none.setObjectName("MutedLabel")
                l.addWidget(none)
            for m in items[:12]:
                any_row = True
                line = QHBoxLayout()
                name = QLabel(m["id"].replace("cli:", "").replace("puter:", ""))
                name.setMinimumWidth(200)
                bar = QProgressBar()
                bar.setRange(0, 100)
                bar.setValue(int(100 * m["n"] / total_all))
                bar.setTextVisible(False)
                bar.setFixedHeight(8)
                info = QLabel(f"{m['n']} req · ≈{int(m['tokens']):,} tok · {m['avg']:.1f}s" + (f" · {m['fail']} failed" if m["fail"] else ""))
                info.setObjectName("MutedLabel")
                line.addWidget(name)
                line.addWidget(bar, 1)
                line.addWidget(info)
                hw = QWidget()
                hw.setLayout(line)
                l.addWidget(hw)
            lay.addWidget(f)

        reset_btn = QPushButton("Reset usage history")
        reset_btn.setObjectName("ChipBtn")

        def _reset() -> None:
            if QMessageBox.question(self, "Reset usage", "Erase the usage history on this computer?") == QMessageBox.StandardButton.Yes:
                U.reset()
                self._refresh_usage_ui()

        reset_btn.clicked.connect(_reset)
        lay.addWidget(reset_btn, 0, Qt.AlignmentFlag.AlignLeft)
        lay.addStretch(1)

    def _refresh_puter_ui(self) -> None:
        from app.puter_bridge import cached_models, get_bridge, signed_in_user, family_of

        user = signed_in_user()
        bridge = get_bridge()
        if bridge is None:
            self.puter_pill.setText("● unavailable")
            self.puter_models_lbl.setText(
                "Puter needs QtWebEngine, which comes with the full PySide6 package (pip install PySide6). "
                "Restart Nexus after installing it."
            )
            self.puter_signin_btn.setEnabled(False)
            self.puter_signout_btn.setVisible(False)
            return
        self.puter_signin_btn.setEnabled(True)
        self.puter_signin_btn.setVisible(not user)
        self.puter_signout_btn.setVisible(bool(user))
        self.puter_pill.setText(f"● signed in as {user}" if user else "● not signed in")
        ms = cached_models()
        fam = {"chatgpt": 0, "claude": 0, "gemini": 0}
        for m in ms:
            f = family_of(m)
            if f in fam:
                fam[f] += 1
        self.puter_models_lbl.setText(
            f"Models available: ChatGPT {fam['chatgpt']}, Claude {fam['claude']}, Gemini {fam['gemini']}. "
            "They appear in the model picker under 'Puter'. Auto mode uses them for fast answers."
            if user else "Sign in to load the model list."
        )

    def _puter_sign_in(self) -> None:
        from app.puter_bridge import get_bridge

        b = get_bridge()
        if b is not None:
            b.sign_in()

    def _puter_sign_out(self) -> None:
        from app.puter_bridge import get_bridge

        b = get_bridge()
        if b is not None:
            b.sign_out()

    def _puter_refresh(self) -> None:
        from app.puter_bridge import get_bridge

        b = get_bridge()
        if b is not None:
            b.refresh()

    def _sign_in_here(self) -> None:
        from app.ui.login_dialog import run_login_from_settings
        try:
            self.parent_win._save_chats()  # flush guest chats so a first account can adopt them
        except Exception:
            pass
        if run_login_from_settings(self, self.parent_win.theme_mode, self.parent_win.palette_id):
            self.parent_win.relaunch_requested = True  # reload chats/keys of the signed-in account
            self.accept()
            self.parent_win.close()

    def _sign_out_provider(self, provider: ProviderId) -> None:
        clear_provider_auth_session(provider)
        save_provider_key(provider, "")
        save_setting_value(f"cli_linked_{provider}", "")
        self.parent_win.api_keys[provider] = ""
        self.key_inputs[provider].clear()
        self.parent_win.provider_sessions = load_all_provider_auth_sessions()
        self.parent_win.refresh_cli_statuses()
        self._refresh_provider_badge(provider)
        if provider in self.cli_pills:
            self._refresh_cli_row(provider)
        self.parent_win.update_account_pill()
        self.parent_win.refresh_model_selector()

    def _reset_preferences(self) -> None:
        self.mode_combo.setCurrentText("light")
        idx = self.palette_combo.findData("ocean")
        if idx >= 0:
            self.palette_combo.setCurrentIndex(idx)
        ff_idx = self.font_family_combo.findData("plus_jakarta")
        if ff_idx >= 0:
            self.font_family_combo.setCurrentIndex(ff_idx)
        self.font_size_combo.setCurrentText("medium")
        self.default_cat_combo.setCurrentIndex(0)
        self.response_style_combo.setCurrentText("balanced")
        self.long_prompt_spin.setValue(15_000)
        self.auto_route_sw.setChecked(True)
        self.show_route_badges_sw.setChecked(True)
        self.send_on_enter_sw.setChecked(True)
        self.prefer_cli_sw.setChecked(True)
        self.memory_enabled_sw.setChecked(True)

    def _save(self) -> None:
        key_added = False
        for pid, inp in self.key_inputs.items():
            typed = inp.text().strip()
            if typed:
                ok, err = validate_api_key_format(pid, typed)
                if not ok:
                    QMessageBox.warning(self, f"Invalid {PROVIDER_PORTALS[pid]['name']} Key", err)
                    return
                self.parent_win.api_keys[pid] = typed
                save_provider_key(pid, typed)
                masked = mask_api_key(typed)
                save_provider_auth_session(
                    pid,
                    {
                        "email": masked,
                        "label": masked,
                        "name": PROVIDER_PORTALS[pid]["name"],
                        "provider": "api_key",
                        "ai_provider": pid,
                    },
                    token="",
                )
                key_added = True

        new_name = self.display_name_input.text().strip()
        if new_name:
            save_setting_value("user_display_name", new_name)
            self.parent_win.user_display_name = new_name

        self.parent_win.active_skills = [
            sid for sid, sw in self.plugin_switches.items() if sw.isChecked()
        ]
        save_setting_value("active_skills", json.dumps(self.parent_win.active_skills))
        self.parent_win._sync_sidebar_skill_checks()
        self.parent_win._sync_plugins_page_checks()

        self.parent_win.memory_enabled = self.memory_enabled_sw.isChecked()
        self.parent_win.memory_depth = int(self.memory_depth_combo.currentData() or 12)
        self.parent_win.memory_facts = [
            self.memory_list.item(i).text().strip()
            for i in range(self.memory_list.count())
            if self.memory_list.item(i).text().strip()
        ]
        save_setting_value("memory_enabled", "1" if self.parent_win.memory_enabled else "0")
        save_setting_value("memory_depth", str(self.parent_win.memory_depth))
        save_setting_value("memory_facts", json.dumps(self.parent_win.memory_facts))

        self.parent_win.theme_mode = self.mode_combo.currentText()
        self.parent_win.palette_id = self.palette_combo.currentData() or "ocean"
        self.parent_win.font_family = str(self.font_family_combo.currentData() or "plus_jakarta")
        self.parent_win.font_size = self.font_size_combo.currentText()
        self.parent_win.default_category = self.default_cat_combo.currentData() or "chat"
        self.parent_win.response_style = self.response_style_combo.currentText()
        self.parent_win.long_prompt_threshold = self.long_prompt_spin.value()
        self.parent_win.auto_route = self.auto_route_sw.isChecked()
        self.parent_win.show_route_badges = self.show_route_badges_sw.isChecked()
        self.parent_win.send_on_enter = self.send_on_enter_sw.isChecked()
        self.parent_win.prefer_cli_auth = self.prefer_cli_sw.isChecked()

        save_setting_value("theme_mode", self.parent_win.theme_mode)
        save_setting_value("palette_id", self.parent_win.palette_id)
        save_setting_value("font_family", self.parent_win.font_family)
        save_setting_value("font_size", self.parent_win.font_size)
        save_setting_value("default_category", self.parent_win.default_category)
        save_setting_value("response_style", self.parent_win.response_style)
        save_setting_value("long_prompt_threshold", str(self.parent_win.long_prompt_threshold))
        save_setting_value("send_on_enter", "1" if self.parent_win.send_on_enter else "0")
        save_setting_value("show_route_badges", "1" if self.parent_win.show_route_badges else "0")
        save_setting_value("prefer_cli_auth", "1" if self.parent_win.prefer_cli_auth else "0")

        if key_added:
            self.parent_win.reload_persisted_chats()

        PROVIDER_COOLDOWN.clear()
        self.parent_win.apply_theme()
        self.parent_win.update_account_pill()
        self.parent_win.refresh_model_selector()
        self.parent_win.render_messages()
        self.parent_win.update_token_estimate()
        self.accept()


class NexusMainWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Nexus M3")
        self.resize(1400, 880)

        self.theme_mode = load_setting_value("theme_mode", "light")
        self.palette_id = load_setting_value("palette_id", "ocean")
        self.font_size = load_setting_value("font_size", "medium")
        self.font_family = load_setting_value("font_family", "plus_jakarta")
        self.default_category: WorkspaceCategory = load_setting_value("default_category", "chat")  # type: ignore[assignment]
        self.response_style = load_setting_value("response_style", "balanced")
        try:
            self.long_prompt_threshold = int(load_setting_value("long_prompt_threshold", "15000") or "15000")
        except Exception:
            self.long_prompt_threshold = 15_000
        self.send_on_enter = load_setting_value("send_on_enter", "1") != "0"
        self.show_route_badges = load_setting_value("show_route_badges", "1") != "0"
        self.prefer_cli_auth = load_setting_value("prefer_cli_auth", "1") != "0"
        self.user_display_name = load_setting_value("user_display_name", "")
        self.memory_enabled = load_setting_value("memory_enabled", "1") != "0"
        try:
            self.memory_depth = int(load_setting_value("memory_depth", "12") or "12")
        except Exception:
            self.memory_depth = 12
        try:
            parsed_facts = json.loads(load_setting_value("memory_facts", "[]") or "[]")
            self.memory_facts: List[str] = [str(x) for x in parsed_facts] if isinstance(parsed_facts, list) else []
        except Exception:
            self.memory_facts = []
        try:
            parsed_skills = json.loads(load_setting_value("active_skills", '["artifacts","extended_thinking","mcp_github"]') or "[]")
            self.active_skills: List[str] = [str(x) for x in parsed_skills] if isinstance(parsed_skills, list) else ["artifacts", "extended_thinking", "mcp_github"]
        except Exception:
            self.active_skills = ["artifacts", "extended_thinking", "mcp_github"]

        self.auto_route = True
        self.category: WorkspaceCategory = (
            self.default_category
            if self.default_category in ("chat", "ai_studio", "local_ai", "plugins")
            else "chat"
        )
        self.sidebar_expanded = True
        self.budgets = TokenBudgetManager()
        self.api_keys: Dict[ProviderId, str] = {
            pid: load_provider_key(pid) for pid in PROVIDER_PORTALS.keys()
        }
        self.provider_sessions = load_all_provider_auth_sessions()
        self.cli_authenticated: Dict[str, bool] = {}
        self.local_runtimes: List[DetectedRuntime] = []
        self.local_models: List[ModelSpec] = []
        self.conversations: Dict[str, List[ChatMessage]] = {"default": []}
        self.conversation_titles: Dict[str, str] = {"default": "New chat"}
        self.conversation_providers: Dict[str, str] = {"default": ""}
        self.conversation_updated_at: Dict[str, float] = {"default": time.time()}
        self.active_chat_id = "default"
        self.attached_files: List[str] = []
        self.attached_context: str = ""
        self.attached_images: List[str] = []
        self.attachments: List[Dict[str, object]] = []
        self._old_workers: List[PromptWorker] = []
        self._stream_label: Optional[QLabel] = None
        self._activity_label: Optional[QLabel] = None
        self._activity_lines: List[str] = []
        self._stream_holder: Optional[QWidget] = None
        self._stream_text = ""
        self._stream_timer = QTimer(self)
        self._stream_timer.setSingleShot(True)
        self._stream_timer.setInterval(60)
        self._stream_timer.timeout.connect(self._flush_stream)
        self.worker: Optional[PromptWorker] = None
        self.local_scan_worker: Optional[LocalScanWorker] = None
        self.local_install_worker: Optional[LocalInstallWorker] = None
        self._gen_started_at = 0.0
        self._current_step_text = ""
        self._composer_centered: Optional[bool] = None
        self._gen_timer = QTimer(self)
        self._gen_timer.setInterval(100)
        self._gen_timer.timeout.connect(self._update_live_timer)

        self.refresh_cli_statuses()
        self._build_ui()
        self.reload_persisted_chats()
        self.apply_theme()
        self.update_account_pill()
        self.refresh_model_selector()
        self.render_messages()
        self.update_token_estimate()
        self.scan_local_ais()
        QTimer.singleShot(400, self._init_puter)
        QTimer.singleShot(2500, self._ensure_shortcuts)
        if self.category != "chat":
            self.switch_category(self.category)
        self.root_stack.setCurrentIndex(1 if self.user_display_name.strip() else 0)
        self._settings_ready = None
        QTimer.singleShot(900, self._prewarm_settings)
        auto_verify_clis_async()
        QTimer.singleShot(2500, self._prewarm_claude)
        for delay in (6000, 15000, 30000):  # picks up agy login check + model list once fetched
            QTimer.singleShot(delay, self.refresh_model_selector)

    def refresh_cli_statuses(self) -> None:
        try:
            statuses = inspect_all_cli_statuses()
            self.cli_authenticated = {
                pid: bool(st.get("installed") and st.get("authenticated"))
                for pid, st in statuses.items()
            }
            if self.cli_authenticated.get("antigravity"):
                self.cli_authenticated["gemini"] = True
                self.cli_authenticated["ai_studio"] = True
        except Exception:
            self.cli_authenticated = {}

    def _build_ui(self) -> None:
        self.backdrop = AmbientBackdropWidget(self.theme_mode, self.palette_id)
        self.setCentralWidget(self.backdrop)

        root_layout = QVBoxLayout(self.backdrop)
        root_layout.setContentsMargins(0, 0, 0, 0)
        root_layout.setSpacing(0)

        self.root_stack = QStackedWidget()
        root_layout.addWidget(self.root_stack)

        # --- ROOT PAGE 0: First-Launch Name Greeting ---
        onboarding_page = QWidget()
        ob_outer = QVBoxLayout(onboarding_page)
        ob_outer.addStretch(1)

        ob_h = QHBoxLayout()
        ob_h.addStretch(1)
        ob_card = QFrame()
        ob_card.setObjectName("OnboardingCard")
        ob_card.setFixedWidth(440)
        attach_glass_shadow(ob_card, blur=44, y_offset=14, alpha=55)
        ob_layout = QVBoxLayout(ob_card)
        ob_layout.setContentsMargins(32, 30, 32, 30)
        ob_layout.setSpacing(14)

        ob_title = QLabel("Welcome to Nexus M3")
        ob_title.setStyleSheet("font-size: 24px; font-weight: 700; letter-spacing: -0.4px;")
        ob_layout.addWidget(ob_title)

        ob_sub = QLabel(
            "One minimal workspace for Gemini, Google AI Studio, Claude, ChatGPT and Local AI.\n"
            "What should we call you?"
        )
        ob_sub.setWordWrap(True)
        ob_sub.setObjectName("GreetingSub")
        ob_layout.addWidget(ob_sub)

        self.onboarding_name_input = QLineEdit()
        self.onboarding_name_input.setPlaceholderText("Enter your first name...")
        self.onboarding_name_input.setMinimumHeight(42)
        self.onboarding_name_input.returnPressed.connect(self._complete_onboarding)
        ob_layout.addWidget(self.onboarding_name_input)

        ob_btn = QPushButton("Continue")
        ob_btn.setObjectName("PrimaryBtn")
        ob_btn.setMinimumHeight(40)
        ob_btn.clicked.connect(self._complete_onboarding)
        ob_layout.addWidget(ob_btn)

        ob_h.addWidget(ob_card)
        ob_h.addStretch(1)
        ob_outer.addLayout(ob_h)
        ob_outer.addStretch(1)
        self.root_stack.addWidget(onboarding_page)

        # --- ROOT PAGE 1: Main 2-Column Workspace ---
        app_page = QWidget()
        main_layout = QHBoxLayout(app_page)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        self.sidebar = QFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(248)
        sb_layout = QVBoxLayout(self.sidebar)
        sb_layout.setContentsMargins(12, 14, 12, 14)
        sb_layout.setSpacing(8)

        sb_top = QHBoxLayout()
        sb_brand = QLabel("Nexus M3")
        sb_brand.setStyleSheet("font-size: 15px; font-weight: 700; padding-left: 6px;")
        sb_top.addWidget(sb_brand)
        sb_top.addStretch(1)
        collapse_btn = QPushButton("◧")
        collapse_btn.setObjectName("GhostIconBtn")
        collapse_btn.setToolTip("Collapse sidebar")
        collapse_btn.clicked.connect(self.toggle_sidebar)
        sb_top.addWidget(collapse_btn)
        sb_layout.addLayout(sb_top)

        new_btn = QPushButton("+  New chat")
        new_btn.setObjectName("SidebarNavBtn")
        new_btn.clicked.connect(self.new_chat)
        sb_layout.addWidget(new_btn)

        self.search_input = QLineEdit()
        self.search_input.setObjectName("SidebarSearch")
        self.search_input.setPlaceholderText("Search chats...")
        self.search_input.textChanged.connect(self.refresh_chat_list)
        sb_layout.addWidget(self.search_input)

        self.btn_nav_chat = QPushButton("Chat")
        self.btn_nav_chat.setObjectName("SidebarNavBtn")
        self.btn_nav_chat.setProperty("active", "true")
        self.btn_nav_chat.clicked.connect(lambda: self.switch_category("chat"))

        self.btn_nav_studio = QPushButton("Google AI Studio")
        self.btn_nav_studio.setObjectName("SidebarNavBtn")
        self.btn_nav_studio.setProperty("active", "false")
        self.btn_nav_studio.clicked.connect(lambda: self.switch_category("ai_studio"))

        self.btn_nav_local = QPushButton("Local AI")
        self.btn_nav_local.setObjectName("SidebarNavBtn")
        self.btn_nav_local.setProperty("active", "false")
        self.btn_nav_local.clicked.connect(lambda: self.switch_category("local_ai"))

        self.btn_nav_plugins = QPushButton("Plugins")
        self.btn_nav_plugins.setObjectName("SidebarNavBtn")
        self.btn_nav_plugins.setProperty("active", "false")
        self.btn_nav_plugins.clicked.connect(lambda: self.switch_category("plugins"))

        sb_layout.addWidget(self.btn_nav_chat)
        sb_layout.addWidget(self.btn_nav_studio)
        sb_layout.addWidget(self.btn_nav_local)
        sb_layout.addWidget(self.btn_nav_plugins)

        # Conditional Official Claude Plugins & Skills (Claude-only)
        self.skills_panel = QFrame()
        self.skills_panel.setObjectName("SubtleCard")
        sk_layout = QVBoxLayout(self.skills_panel)
        sk_layout.setContentsMargins(10, 10, 10, 10)
        sk_layout.setSpacing(4)
        sk_title = QLabel("Claude Plugins & Skills")
        sk_title.setObjectName("SectionLabel")
        sk_layout.addWidget(sk_title)

        self.skill_checks: Dict[str, QCheckBox] = {}
        plugins_lbl = QLabel("MCP Plugins (Claude Only)")
        plugins_lbl.setObjectName("MutedLabel")
        plugins_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; padding-left: 4px;")
        sk_layout.addWidget(plugins_lbl)
        for sk in [s for s in CLAUDE_OFFICIAL_SKILLS if s.is_plugin]:
            cb = QCheckBox(sk.name)
            cb.setToolTip(sk.description)
            cb.setChecked(sk.id in self.active_skills)
            cb.toggled.connect(self._sync_skills)
            self.skill_checks[sk.id] = cb
            sk_layout.addWidget(cb)

        core_lbl = QLabel("Core Skills")
        core_lbl.setObjectName("MutedLabel")
        core_lbl.setStyleSheet("font-size: 10.5px; font-weight: 700; padding-left: 4px; margin-top: 4px;")
        sk_layout.addWidget(core_lbl)
        for sk in [s for s in CLAUDE_OFFICIAL_SKILLS if not s.is_plugin]:
            cb = QCheckBox(sk.name)
            cb.setToolTip(sk.description)
            cb.setChecked(sk.id in self.active_skills)
            cb.toggled.connect(self._sync_skills)
            self.skill_checks[sk.id] = cb
            sk_layout.addWidget(cb)
        self.skills_panel.setVisible(False)
        sb_layout.addWidget(self.skills_panel)

        recents_lbl = QLabel("All AI History")
        recents_lbl.setObjectName("SectionLabel")
        sb_layout.addWidget(recents_lbl)

        self.chat_list = QListWidget()
        sb_layout.addWidget(self.chat_list, 1)

        sb_footer = QHBoxLayout()
        sb_footer.setContentsMargins(4, 6, 4, 0)
        sb_footer.setSpacing(8)

        self.avatar_lbl = QLabel("N")
        self.avatar_lbl.setObjectName("AvatarBadge")
        self.avatar_lbl.setFixedSize(30, 30)
        self.avatar_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        sb_footer.addWidget(self.avatar_lbl)

        self.acct_btn = QPushButton("Settings & Accounts")
        self.acct_btn.setObjectName("SidebarNavBtn")
        self.acct_btn.clicked.connect(self.open_settings)
        sb_footer.addWidget(self.acct_btn, 1)
        sb_layout.addLayout(sb_footer)

        main_layout.addWidget(self.sidebar)

        # Right Workspace
        workspace = QWidget()
        ws_layout = QVBoxLayout(workspace)
        ws_layout.setContentsMargins(0, 0, 0, 0)
        ws_layout.setSpacing(0)

        topbar = QFrame()
        topbar.setObjectName("TopBar")
        tb_layout = QHBoxLayout(topbar)
        tb_layout.setContentsMargins(16, 10, 18, 4)
        tb_layout.setSpacing(8)

        self.reopen_sb_btn = QPushButton("◧")
        self.reopen_sb_btn.setObjectName("GhostIconBtn")
        self.reopen_sb_btn.setToolTip("Show sidebar")
        self.reopen_sb_btn.setVisible(False)
        self.reopen_sb_btn.clicked.connect(self.toggle_sidebar)
        tb_layout.addWidget(self.reopen_sb_btn)

        self.top_title_lbl = QLabel("")
        self.top_title_lbl.setObjectName("MutedLabel")
        tb_layout.addWidget(self.top_title_lbl)
        tb_layout.addStretch(1)

        self.theme_toggle_btn = QPushButton("Light / Dark")
        self.theme_toggle_btn.setObjectName("GhostIconBtn")
        self.theme_toggle_btn.clicked.connect(self._quick_toggle_theme)
        tb_layout.addWidget(self.theme_toggle_btn)

        import_btn = QPushButton("Import chats")
        import_btn.setObjectName("GhostIconBtn")
        import_btn.setToolTip("Import history from a ChatGPT or Claude data export (.zip / conversations.json)")
        import_btn.clicked.connect(self.import_chats)
        tb_layout.addWidget(import_btn)

        top_settings_btn = QPushButton("Accounts")
        top_settings_btn.setObjectName("GhostIconBtn")
        top_settings_btn.clicked.connect(self.open_settings)
        tb_layout.addWidget(top_settings_btn)
        ws_layout.addWidget(topbar)

        # Stack: Page 0 = Chat | Page 1 = Embedded Google AI Studio | Page 2 = Local AI Hub
        self.stack = QStackedWidget()

        # Page 0: Chat Stage
        chat_page = QWidget()
        self.chat_page_layout = QVBoxLayout(chat_page)
        self.chat_page_layout.setContentsMargins(24, 6, 24, 22)
        self.chat_page_layout.setSpacing(12)

        self.empty_hero = QWidget()
        hero_v = QVBoxLayout(self.empty_hero)
        hero_v.setContentsMargins(0, 0, 0, 0)
        hero_v.setSpacing(14)
        hero_v.addStretch(1)

        self.greeting_label = QLabel(_time_greeting(self.user_display_name))
        self.greeting_label.setObjectName("GreetingTitle")
        self.greeting_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_v.addWidget(self.greeting_label)

        self.greeting_sub = QLabel(
            "Press Enter to route to the optimal AI — seamless context across token failovers."
        )
        self.greeting_sub.setObjectName("GreetingSub")
        self.greeting_sub.setAlignment(Qt.AlignmentFlag.AlignCenter)
        hero_v.addWidget(self.greeting_sub)

        chips_row = QHBoxLayout()
        chips_row.addStretch(1)
        chips_row.setSpacing(8)
        for label, prompt_txt in [
            ("Write", "Help me draft a concise, clear message about "),
            ("Code", "Write a clean, well-typed implementation for "),
            ("Reasoning", "Prove and step through the edge cases of "),
            ("Android Studio", "__OPEN_STUDIO__"),
            ("Local AI", "__OPEN_LOCAL__"),
        ]:
            chip = QPushButton(label)
            chip.setObjectName("SuggestionChip")
            chip.clicked.connect(lambda _=False, t=prompt_txt: self._use_suggestion(t))
            chips_row.addWidget(chip)
        chips_row.addStretch(1)
        hero_v.addLayout(chips_row)
        hero_v.addStretch(1)

        self.msg_scroll = QScrollArea()
        self.msg_scroll.setWidgetResizable(True)
        self.msg_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.msg_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.msg_column = QWidget()
        self.msg_column.setObjectName("MsgColumn")
        self.msg_column.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.msg_layout = QVBoxLayout(self.msg_column)
        self.msg_layout.setContentsMargins(6, 12, 6, 12)
        self.msg_layout.setSpacing(8)
        self.msg_scroll.setWidget(self.msg_column)

        self.live_status_bar = QLabel("")
        self.live_status_bar.setObjectName("MutedLabel")
        self.live_status_bar.setStyleSheet("font-size: 12px; font-weight: 600; padding: 2px 6px;")
        self.live_status_bar.setVisible(False)

        self.composer_wrap = QWidget()
        self.composer_wrap.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        cw_layout = QVBoxLayout(self.composer_wrap)
        cw_layout.setContentsMargins(0, 6, 0, 0)
        cw_layout.setSpacing(6)
        cw_layout.addWidget(self.live_status_bar)

        self.composer = QFrame()
        self.composer.setObjectName("ComposerCapsule")
        attach_glass_shadow(self.composer, blur=36, y_offset=12, alpha=48)
        comp_layout = QVBoxLayout(self.composer)
        comp_layout.setContentsMargins(16, 12, 14, 10)
        comp_layout.setSpacing(6)

        self.attached_label = QLabel("")  # kept for compatibility; previews live in the strip below
        self.attached_label.setVisible(False)
        self.attach_strip = QWidget()
        self.attach_strip_layout = QHBoxLayout(self.attach_strip)
        self.attach_strip_layout.setContentsMargins(0, 0, 0, 2)
        self.attach_strip_layout.setSpacing(8)
        self.attach_strip.setVisible(False)
        comp_layout.addWidget(self.attach_strip)

        self.prompt_input = PromptTextEdit()
        self.prompt_input.setObjectName("PromptBox")
        self.prompt_input.setFixedHeight(58)
        self.prompt_input.setPlaceholderText("How can I help you today?")
        self._token_timer = QTimer(self)
        self._token_timer.setSingleShot(True)
        self._token_timer.setInterval(250)
        self._token_timer.timeout.connect(self.update_token_estimate)
        self.prompt_input.textChanged.connect(self._token_timer.start)
        self.prompt_input.submit_requested.connect(self.send_prompt)
        self.prompt_input.files_attached.connect(self._attach_paths)
        comp_layout.addWidget(self.prompt_input)

        comp_bottom = QHBoxLayout()
        comp_bottom.setSpacing(6)

        add_file_btn = QPushButton("+")
        add_file_btn.setObjectName("GhostIconBtn")
        add_file_btn.setToolTip("Attach files")
        add_file_btn.setStyleSheet("font-size: 16px; font-weight: 600; padding: 3px 10px;")
        add_file_btn.clicked.connect(self.add_files)
        comp_bottom.addWidget(add_file_btn)

        self.token_status_label = QLabel("Est. ~0 tokens")
        self.token_status_label.setObjectName("MutedLabel")
        self.token_status_label.setStyleSheet("font-size: 11.5px;")
        comp_bottom.addWidget(self.token_status_label, 1)

        self.model_combo = QComboBox()
        self.model_combo.setObjectName("ModelPillCombo")
        self.model_combo.setMinimumWidth(160)
        self.model_combo.currentIndexChanged.connect(self._on_model_changed)
        comp_bottom.addWidget(self.model_combo)

        self.send_btn = QPushButton("Send")
        self.send_btn.setObjectName("SendCircleBtn")
        self.send_btn.clicked.connect(self._on_send_clicked)
        comp_bottom.addWidget(self.send_btn)

        comp_layout.addLayout(comp_bottom)
        cw_layout.addWidget(self.composer)

        self.chat_page_layout.addWidget(self.empty_hero, 1)
        self.chat_page_layout.addWidget(self.msg_scroll, 1)
        self.chat_page_layout.addWidget(self.composer_wrap)
        self.stack.addWidget(chat_page)

        # Page 1: Seamless Native Google AI Studio
        studio_page = QWidget()
        studio_layout = QVBoxLayout(studio_page)
        studio_layout.setContentsMargins(0, 0, 0, 0)
        studio_layout.setSpacing(0)

        studio_layout.addStretch(1)
        card = QFrame()
        card.setObjectName("SubtleCard")
        card.setMaximumWidth(560)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(32, 28, 32, 28)
        cl.setSpacing(12)
        st_title = QLabel("Google AI Studio")
        st_title.setStyleSheet("font-size: 22px; font-weight: 700;")
        st_text = QLabel(
            "Build Android apps with the conversation on the left and the emulated device on the right. "
            "Google blocks sign-in inside embedded apps, so AI Studio opens in your own browser as an app window "
            "- your normal Google login works there and stays signed in."
        )
        st_text.setWordWrap(True)
        st_text.setObjectName("MutedLabel")
        self.studio_open_btn = QPushButton("Open Google AI Studio")
        self.studio_open_btn.setObjectName("PrimaryBtn")
        self.studio_open_btn.clicked.connect(self._open_studio_window)
        self.studio_status_lbl = QLabel("")
        self.studio_status_lbl.setObjectName("MutedLabel")
        self.studio_status_lbl.setWordWrap(True)
        cl.addWidget(st_title)
        cl.addWidget(st_text)
        cl.addWidget(self.studio_open_btn)
        cl.addWidget(self.studio_status_lbl)
        row_c = QHBoxLayout()
        row_c.addStretch(1)
        row_c.addWidget(card)
        row_c.addStretch(1)
        studio_layout.addLayout(row_c)
        studio_layout.addStretch(2)
        self._studio_opened = False
        self.stack.addWidget(studio_page)

        # Page 2: Local AI Discovery & Installer
        local_page = self._build_local_ai_page()
        self.stack.addWidget(local_page)

        # Page 3: Plugins & REA (GitHub)
        plugins_page = self._build_plugins_page()
        self.stack.addWidget(plugins_page)

        ws_layout.addWidget(self.stack, 1)
        main_layout.addWidget(workspace, 1)
        self.root_stack.addWidget(app_page)

        self.root_stack.setCurrentIndex(1 if self.user_display_name.strip() else 0)
        self.update_account_pill()
        self.refresh_chat_list()

    def _build_plugins_page(self) -> QWidget:
        """Plugin store: browse, Install (real download / connector registration), then Enable."""
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 14, 28, 20)
        outer.setSpacing(10)

        top = QHBoxLayout()
        htitle = QLabel("Plugin Store")
        htitle.setStyleSheet("font-size: 20px; font-weight: 700;")
        top.addWidget(htitle)
        top.addStretch(1)
        self.plugins_search_input = QLineEdit()
        self.plugins_search_input.setPlaceholderText("Search skills, connectors...")
        self.plugins_search_input.setMinimumWidth(280)
        self.plugins_search_input.textChanged.connect(self._filter_plugins_page)
        top.addWidget(self.plugins_search_input)
        outer.addLayout(top)

        sub = QLabel("Official Claude skills and MCP connectors. Install downloads them to your computer; Enable turns them on for Claude chats. Only shown for Claude.")
        sub.setObjectName("MutedLabel")
        sub.setWordWrap(True)
        outer.addWidget(sub)

        chips = QHBoxLayout()
        chips.setSpacing(6)
        self._plugin_filter = "all"
        self._plugin_filter_btns: Dict[str, QPushButton] = {}
        for key, label in (("all", "All"), ("installed", "Installed"), ("skill", "Skills"),
                           ("connector", "Connectors"), ("builtin", "Built-in")):
            cb = QPushButton(label)
            cb.setObjectName("ChipBtn")
            cb.setCheckable(True)
            cb.setChecked(key == "all")
            cb.clicked.connect(lambda _=False, k=key: self._set_plugin_filter(k))
            chips.addWidget(cb)
            self._plugin_filter_btns[key] = cb
        chips.addStretch(1)
        outer.addLayout(chips)

        self.plugin_status_lbl = QLabel("")
        self.plugin_status_lbl.setObjectName("MutedLabel")
        outer.addWidget(self.plugin_status_lbl)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        inner = QWidget()
        grid = QGridLayout(inner)
        grid.setContentsMargins(2, 2, 2, 16)
        grid.setSpacing(12)

        self.plugins_page_checks: Dict[str, QCheckBox] = {}
        self.plugin_cards: List[tuple[str, QFrame]] = []
        self._plugin_widgets: Dict[str, Dict[str, object]] = {}
        self._plugin_workers: List[PluginWorker] = []
        for i, sk in enumerate(CLAUDE_OFFICIAL_SKILLS):
            card = QFrame()
            card.setObjectName("SubtleCard")
            card.setMinimumHeight(150)
            cl = QVBoxLayout(card)
            cl.setContentsMargins(16, 14, 16, 12)
            cl.setSpacing(6)
            kind = plugin_kind(sk)
            kind_label = {"skill": "Skill", "connector": "Connector (MCP)", "builtin": "Built-in"}[kind]
            title = QLabel(sk.name)
            title.setObjectName("SectionTitle")
            title.setWordWrap(True)
            meta = QLabel(f"{kind_label} · {sk.source_tag or sk.category}")
            meta.setObjectName("MutedLabel")
            meta.setStyleSheet("font-size: 11px;")
            desc = QLabel(sk.description)
            desc.setWordWrap(True)
            desc.setObjectName("MutedLabel")
            cl.addWidget(title)
            cl.addWidget(meta)
            cl.addWidget(desc, 1)
            row = QHBoxLayout()
            inst = QPushButton("Install")
            inst.setObjectName("PrimaryBtn")
            inst.clicked.connect(lambda _=False, sid=sk.id: self._plugin_install_toggle(sid))
            row.addWidget(inst)
            row.addStretch(1)
            en = QCheckBox("Enabled")
            en.toggled.connect(lambda checked, sid=sk.id: self._toggle_plugin_from_page(sid, checked))
            row.addWidget(en)
            cl.addLayout(row)
            grid.addWidget(card, i // 2, i % 2)
            self.plugins_page_checks[sk.id] = en
            self._plugin_widgets[sk.id] = {"install": inst, "kind": kind, "card": card}
            self.plugin_cards.append(((sk.name + " " + sk.description + " " + sk.category + " " + kind_label).lower(), card))
        grid.setRowStretch(len(CLAUDE_OFFICIAL_SKILLS) // 2 + 1, 1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        self._refresh_plugin_cards()
        return page

    def _set_plugin_filter(self, key: str) -> None:
        self._plugin_filter = key
        for k, b in self._plugin_filter_btns.items():
            b.setChecked(k == key)
        self._filter_plugins_page()

    def _refresh_plugin_cards(self) -> None:
        for sk in CLAUDE_OFFICIAL_SKILLS:
            w = self._plugin_widgets.get(sk.id)
            if not w:
                continue
            installed = plugin_installed(sk)
            btn: QPushButton = w["install"]  # type: ignore[assignment]
            if w["kind"] == "builtin":
                btn.setText("Built in")
                btn.setEnabled(False)
            else:
                btn.setText("Remove" if installed else "Install")
                btn.setObjectName("ChipBtn" if installed else "PrimaryBtn")
                btn.style().unpolish(btn)
                btn.style().polish(btn)
                btn.setEnabled(True)
            en = self.plugins_page_checks[sk.id]
            en.blockSignals(True)
            en.setEnabled(installed)
            en.setChecked(installed and sk.id in self.active_skills)
            en.blockSignals(False)
        self._filter_plugins_page()

    def _plugin_install_toggle(self, sid: str) -> None:
        sk = next(x for x in CLAUDE_OFFICIAL_SKILLS if x.id == sid)
        btn: QPushButton = self._plugin_widgets[sid]["install"]  # type: ignore[assignment]
        installing = not plugin_installed(sk)
        btn.setEnabled(False)
        btn.setText("Installing..." if installing else "Removing...")
        self.plugin_status_lbl.setText(("Downloading " if installing else "Removing ") + sk.name + "...")
        worker = PluginWorker(sk, installing)
        self._plugin_workers.append(worker)
        worker.done.connect(self._on_plugin_done)
        worker.start()

    def _on_plugin_done(self, sid: str, installed: bool, ok: bool, msg: str) -> None:
        self.plugin_status_lbl.setText(msg)
        if ok and installed and sid not in self.active_skills:
            self.active_skills.append(sid)  # enable right after a successful install
            save_setting_value("active_skills", json.dumps(self.active_skills))
            self._sync_sidebar_skill_checks()
        if ok and not installed and sid in self.active_skills:
            self.active_skills = [x for x in self.active_skills if x != sid]
            save_setting_value("active_skills", json.dumps(self.active_skills))
            self._sync_sidebar_skill_checks()
        self._refresh_plugin_cards()

    def _filter_plugins_page(self) -> None:
        q = self.plugins_search_input.text().strip().lower()
        by_card = {id(w["card"]): sk for sk in CLAUDE_OFFICIAL_SKILLS for w in [self._plugin_widgets.get(sk.id, {})] if w}
        for haystack, card in self.plugin_cards:
            sk = by_card.get(id(card))
            ok_text = (not q) or (q in haystack)
            ok_kind = True
            if sk is not None and self._plugin_filter != "all":
                if self._plugin_filter == "installed":
                    ok_kind = plugin_installed(sk) and plugin_kind(sk) != "builtin"
                else:
                    ok_kind = plugin_kind(sk) == self._plugin_filter
            card.setVisible(ok_text and ok_kind)

    def _toggle_plugin_from_page(self, sid: str, checked: bool) -> None:
        if checked and sid not in self.active_skills:
            self.active_skills.append(sid)
        elif not checked and sid in self.active_skills:
            self.active_skills = [x for x in self.active_skills if x != sid]
        save_setting_value("active_skills", json.dumps(self.active_skills))
        self._sync_sidebar_skill_checks()

    def _sync_plugins_page_checks(self) -> None:
        if not hasattr(self, "_plugin_widgets"):
            return
        self._refresh_plugin_cards()

    def _build_local_ai_page(self) -> QWidget:
        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(28, 12, 28, 24)
        outer.setSpacing(14)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.setContentsMargins(4, 4, 4, 16)
        layout.setSpacing(16)

        # Header Card
        hdr_card = QFrame()
        hdr_card.setObjectName("SubtleCard")
        hl = QHBoxLayout(hdr_card)
        hl.setContentsMargins(18, 16, 18, 16)
        hl.setSpacing(12)

        text_col = QVBoxLayout()
        htitle = QLabel("Local AI Models & Runtimes")
        htitle.setStyleSheet("font-size: 18px; font-weight: 700;")
        hsub = QLabel(
            "Discover local AI servers on this PC, install Ollama models for offline use, and chat with zero cloud limits."
        )
        hsub.setObjectName("MutedLabel")
        hsub.setWordWrap(True)
        text_col.addWidget(htitle)
        text_col.addWidget(hsub)
        hl.addLayout(text_col, 1)

        scan_btn = QPushButton("Scan Local AI")
        scan_btn.setObjectName("ChipBtn")
        scan_btn.clicked.connect(self.scan_local_ais)

        install_ollama_btn = QPushButton("Install Ollama")
        install_ollama_btn.setObjectName("PrimaryBtn")
        install_ollama_btn.clicked.connect(self._install_ollama)

        start_ollama_btn = QPushButton("Start Ollama")
        start_ollama_btn.setObjectName("ChipBtn")
        start_ollama_btn.clicked.connect(self._start_ollama)

        hl.addWidget(scan_btn)
        hl.addWidget(start_ollama_btn)
        hl.addWidget(install_ollama_btn)
        layout.addWidget(hdr_card)

        # Detected Runtimes & Installed Models container
        self.runtime_cards_layout = QVBoxLayout()
        self.runtime_cards_layout.setSpacing(8)
        layout.addLayout(self.runtime_cards_layout)

        # Search + Custom Pull Row
        search_card = QFrame()
        search_card.setObjectName("SubtleCard")
        sl = QHBoxLayout(search_card)
        sl.setContentsMargins(14, 10, 14, 10)
        sl.setSpacing(10)

        self.local_search_input = QLineEdit()
        self.local_search_input.setPlaceholderText(
            "Search local models or type any Ollama tag (e.g. llama3.2:3b, qwen2.5-coder:7b)..."
        )
        self.local_search_input.textChanged.connect(self._render_local_catalog)
        sl.addWidget(self.local_search_input, 1)

        pull_custom_btn = QPushButton("Pull Custom Tag")
        pull_custom_btn.setObjectName("PrimaryBtn")
        pull_custom_btn.clicked.connect(self._pull_custom_local_tag)
        sl.addWidget(pull_custom_btn)
        layout.addWidget(search_card)

        cat_lbl = QLabel("Recommended Local Models")
        cat_lbl.setObjectName("SectionTitle")
        layout.addWidget(cat_lbl)

        self.local_catalog_layout = QVBoxLayout()
        self.local_catalog_layout.setSpacing(10)
        layout.addLayout(self.local_catalog_layout)

        # Live Install Output Log
        log_lbl = QLabel("Installation & Runtime Output")
        log_lbl.setObjectName("SectionTitle")
        layout.addWidget(log_lbl)

        self.local_log_box = QTextEdit()
        self.local_log_box.setReadOnly(True)
        self.local_log_box.setFixedHeight(120)
        self.local_log_box.setPlaceholderText("Model download and runtime logs will appear here...")
        layout.addWidget(self.local_log_box)

        layout.addStretch(1)
        scroll.setWidget(inner)
        outer.addWidget(scroll, 1)
        self._render_local_catalog()
        return page

    def scan_local_ais(self) -> None:
        self.local_scan_worker = LocalScanWorker()
        self.local_scan_worker.scanned.connect(self._on_local_scanned)
        self.local_scan_worker.start()

    def _on_local_scanned(self, runtimes: List[DetectedRuntime], models: List[ModelSpec]) -> None:
        self.local_runtimes = runtimes
        self.local_models = models
        self.refresh_model_selector()
        self.update_token_estimate()

        while self.runtime_cards_layout.count():
            item = self.runtime_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        for rt in runtimes:
            card = QFrame()
            card.setObjectName("SubtleCard")
            rl = QHBoxLayout(card)
            rl.setContentsMargins(14, 10, 14, 10)
            rl.setSpacing(10)

            info = QVBoxLayout()
            name_lbl = QLabel(f"{rt.name} ({rt.endpoint})")
            name_lbl.setObjectName("SectionTitle")
            detail = (
                f"Detected {len(rt.models)} installed model(s): {', '.join(rt.models[:5])}"
                if rt.models
                else ("Server running (no models pulled yet)" if rt.running else ("CLI installed · server stopped" if rt.installed_cli else "Not detected on localhost"))
            )
            sub_lbl = QLabel(detail)
            sub_lbl.setObjectName("MutedLabel")
            sub_lbl.setWordWrap(True)
            info.addWidget(name_lbl)
            info.addWidget(sub_lbl)
            rl.addLayout(info, 1)

            badge = QLabel("Running" if rt.running else ("Installed" if rt.installed_cli else "Offline"))
            badge.setObjectName("StatusPillOk" if (rt.running or rt.installed_cli) else "StatusPill")
            rl.addWidget(badge)

            if rt.models:
                use_btn = QPushButton("Chat Locally")
                use_btn.setObjectName("ChipBtn")
                first_id = f"local:{rt.id}:{rt.models[0]}"
                use_btn.clicked.connect(lambda _=False, mid=first_id: self._use_local_model_in_chat(mid))
                rl.addWidget(use_btn)

            self.runtime_cards_layout.addWidget(card)

        self._render_local_catalog()

    def _render_local_catalog(self) -> None:
        while self.local_catalog_layout.count():
            item = self.local_catalog_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        q = self.local_search_input.text().strip().lower() if hasattr(self, "local_search_input") else ""
        installed_names = {m.id.split(":", 2)[-1] for m in self.local_models}

        for item_spec in LOCAL_AI_CATALOG:
            if q and q not in (item_spec.name + " " + item_spec.tag + " " + item_spec.summary).lower():
                continue
            card = QFrame()
            card.setObjectName("SubtleCard")
            cl = QHBoxLayout(card)
            cl.setContentsMargins(16, 12, 16, 12)
            cl.setSpacing(12)

            col = QVBoxLayout()
            title = QLabel(f"{item_spec.name}  ·  {item_spec.size_label}  ·  {item_spec.min_ram_gb}GB+ RAM")
            title.setObjectName("SectionTitle")
            desc = QLabel(f"{item_spec.family} · {item_spec.summary}")
            desc.setObjectName("MutedLabel")
            desc.setWordWrap(True)
            col.addWidget(title)
            col.addWidget(desc)
            cl.addLayout(col, 1)

            is_installed = item_spec.tag in installed_names or any(
                n.startswith(item_spec.tag.split(":")[0]) for n in installed_names
            )
            if is_installed:
                pill = QLabel("Installed")
                pill.setObjectName("StatusPillOk")
                cl.addWidget(pill)
                use_btn = QPushButton("Use in Chat")
                use_btn.setObjectName("PrimaryBtn")
                use_btn.clicked.connect(
                    lambda _=False, tag=item_spec.tag: self._use_local_model_in_chat(f"local:ollama:{tag}")
                )
                cl.addWidget(use_btn)
            else:
                pull_btn = QPushButton(f"Install ({item_spec.tag})")
                pull_btn.setObjectName("ChipBtn")
                pull_btn.clicked.connect(lambda _=False, tag=item_spec.tag: self._pull_local_model(tag))
                cl.addWidget(pull_btn)

            self.local_catalog_layout.addWidget(card)

    def _use_local_model_in_chat(self, model_id: str) -> None:
        self.switch_category("chat")
        idx = self.model_combo.findData(model_id)
        if idx >= 0:
            self.model_combo.setCurrentIndex(idx)

    def _install_ollama(self) -> None:
        self.local_log_box.append("Starting Ollama installation...")
        self.local_install_worker = LocalInstallWorker("install_ollama")
        self.local_install_worker.log_line.connect(self.local_log_box.append)
        self.local_install_worker.done.connect(self._on_local_install_done)
        self.local_install_worker.start()

    def _start_ollama(self) -> None:
        ok, msg = start_ollama_daemon()
        self.local_log_box.append(msg)
        if ok:
            self.scan_local_ais()

    def _pull_custom_local_tag(self) -> None:
        tag = self.local_search_input.text().strip()
        if not tag:
            self.local_log_box.append("Type an Ollama model tag first (for example: llama3.2:3b).")
            return
        self._pull_local_model(tag)

    def _pull_local_model(self, tag: str) -> None:
        self.local_log_box.append(f"Pulling local model '{tag}'...")
        self.local_install_worker = LocalInstallWorker("pull_model", tag)
        self.local_install_worker.log_line.connect(self.local_log_box.append)
        self.local_install_worker.done.connect(self._on_local_install_done)
        self.local_install_worker.start()

    def _on_local_install_done(self, ok: bool, msg: str) -> None:
        self.local_log_box.append(msg)
        self.scan_local_ais()
        if not ok and "ollama.com" in msg:
            webbrowser.open("https://ollama.com/download", new=2)

    def _complete_onboarding(self) -> None:
        name = self.onboarding_name_input.text().strip()
        if not name:
            self.onboarding_name_input.setFocus()
            return
        self.user_display_name = name
        save_setting_value("user_display_name", name)
        self.update_account_pill()
        self.greeting_label.setText(_time_greeting(name))
        self.root_stack.setCurrentIndex(1)
        fade_in_widget(self.root_stack.currentWidget(), duration_ms=260)

    def _open_studio_window(self) -> None:
        ok, msg = open_app_window("https://aistudio.google.com/")
        self.studio_status_lbl.setText(msg)
        if ok:
            self._studio_opened = True

    def _ensure_studio_loaded(self) -> None:
        """Opens AI Studio automatically the first time you visit the page."""
        if not self._studio_opened:
            self._open_studio_window()

    def _quick_toggle_theme(self) -> None:
        self.theme_mode = "light" if self.theme_mode == "dark" else "dark"
        save_setting_value("theme_mode", self.theme_mode)
        self.apply_theme()

    def update_account_pill(self) -> None:
        sessions = getattr(self, "provider_sessions", None) or load_all_provider_auth_sessions()
        active_keys = sum(1 for v in self.api_keys.values() if v.strip())
        first_sess = next(iter(sessions.values()), None)
        label_hint = (first_sess or {}).get("label") or (first_sess or {}).get("email") or ""
        name = self.user_display_name.strip() or load_setting_value("user_display_name", "")
        initial = (name[:1] or label_hint[:1] or "N").upper()
        self.avatar_lbl.setText(initial)
        total_connected = max(len(sessions), active_keys)
        if total_connected > 0:
            label = f"{name or 'Nexus'} ({total_connected} AI)"
        else:
            label = name or "Accounts & API Keys"
        self.acct_btn.setText(label)
        self.greeting_label.setText(_time_greeting(name))

    def toggle_sidebar(self) -> None:
        self.sidebar_expanded = not self.sidebar_expanded
        target = 248 if self.sidebar_expanded else 0
        self.sidebar.setMinimumWidth(0)
        anim = QPropertyAnimation(self.sidebar, b"maximumWidth", self)
        anim.setDuration(200)
        anim.setStartValue(self.sidebar.width())
        anim.setEndValue(target)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        self.reopen_sb_btn.setVisible(not self.sidebar_expanded)

    def apply_theme(self) -> None:
        app = QApplication.instance()
        if isinstance(app, QApplication):
            apply_qt_palette(app, self.theme_mode, self.palette_id)
        self.backdrop.set_theme(self.theme_mode, self.palette_id)
        self.setStyleSheet(
            build_m3_qss(self.theme_mode, self.palette_id, self.font_size, self.font_family)
        )
        self.theme_toggle_btn.setText("Dark mode" if self.theme_mode == "light" else "Light mode")

        t = get_theme_tokens(self.theme_mode, self.palette_id)
        font_spec = next((f for f in FONT_OPTIONS if f.id == self.font_family), FONT_OPTIONS[0])
        prompt_pt = 13 if self.font_size == "small" else (16 if self.font_size == "large" else 14.5)
        self.prompt_input.send_on_enter = self.send_on_enter
        self.prompt_input.setStyleSheet(
            f"QTextEdit#PromptBox {{"
            f"background-color: {t['prompt_inner_bg']};"
            f"color: {t['text']};"
            f"border: 1px solid {t['border']};"
            f"border-radius: 14px;"
            f"padding: 8px 10px;"
            f"font-family: {font_spec.qss_family};"
            f"font-size: {prompt_pt}px;"
            f"}}"
        )
        vp = self.prompt_input.viewport()
        vp_pal = vp.palette()
        vp_pal.setColor(QPalette.ColorRole.Base, QColor(t["prompt_inner_bg"]))
        vp_pal.setColor(QPalette.ColorRole.Text, QColor(t["text"]))
        vp_pal.setColor(QPalette.ColorRole.PlaceholderText, QColor(t["text_muted"]))
        vp.setPalette(vp_pal)
        vp.setAutoFillBackground(True)

    def switch_category(self, cat: WorkspaceCategory) -> None:
        self.category = cat
        self.btn_nav_chat.setProperty("active", "true" if cat == "chat" else "false")
        self.btn_nav_studio.setProperty("active", "true" if cat == "ai_studio" else "false")
        self.btn_nav_local.setProperty("active", "true" if cat == "local_ai" else "false")
        self.btn_nav_plugins.setProperty("active", "true" if cat == "plugins" else "false")
        for b in (self.btn_nav_chat, self.btn_nav_studio, self.btn_nav_local, self.btn_nav_plugins):
            b.style().unpolish(b)
            b.style().polish(b)

        if cat == "ai_studio":
            self.top_title_lbl.setText("Google AI Studio")
            self._ensure_studio_loaded()
            self.stack.setCurrentIndex(1)
            fade_in_widget(self.stack.currentWidget())
        elif cat == "local_ai":
            self.top_title_lbl.setText("Local AI")
            self.stack.setCurrentIndex(2)
            fade_in_widget(self.stack.currentWidget())
            self.scan_local_ais()
        elif cat == "plugins":
            self.top_title_lbl.setText("Plugins")
            self.stack.setCurrentIndex(3)
            self._sync_plugins_page_checks()
        else:
            self.top_title_lbl.setText("")
            self.stack.setCurrentIndex(0)
            fade_in_widget(self.stack.currentWidget())
            self.refresh_model_selector()
            self.render_messages()
            self.update_token_estimate()

        self._update_skills_visibility()

    def _ensure_shortcuts(self, force: bool = False) -> None:
        """Desktop + Start menu / app launcher shortcuts for the packaged .exe / AppImage (never when run from source)."""
        try:
            from app import shortcuts

            if os.name == "nt":  # PowerShell takes a second: keep it off the UI thread
                import threading

                threading.Thread(target=lambda: shortcuts.create_shortcuts(force), daemon=True).start()
            else:
                shortcuts.create_shortcuts(force)
        except Exception:
            pass

    def _init_puter(self) -> None:
        """Starts the hidden Puter page (ChatGPT/Claude/Gemini through the user's Puter account)."""
        try:
            from app.puter_bridge import init_bridge

            b = init_bridge(self)
            if b is not None:
                b.changed.connect(self._on_puter_changed)
        except Exception:
            pass

    def _on_puter_changed(self) -> None:
        self.refresh_model_selector()
        dlg = getattr(self, "_settings_dlg", None)
        try:
            if dlg is not None and dlg.isVisible():
                dlg._refresh_puter_ui()
        except Exception:
            pass

    def refresh_model_selector(self) -> None:
        configured: Dict[ProviderId, bool] = {
            p: bool(k.strip() or self.cli_authenticated.get(p, False))
            for p, k in self.api_keys.items()
        }
        configured["local"] = len(self.local_models) > 0
        supported = get_supported_models(self.category, configured, local_models=self.local_models)
        prev = self.model_combo.currentData()
        self.model_combo.blockSignals(True)
        self.model_combo.clear()
        self.model_combo.addItem("Auto · Optimal AI", "auto")

        def _group(m: ModelSpec) -> int:
            return 0 if m.id.startswith("cli:") else 1 if m.id.startswith("puter:") else 3 if m.provider == "local" else 2

        titles = {0: "CLI  ·  your CLI logins", 1: "Puter  ·  no key needed", 2: "API keys", 3: "Local (offline)"}
        last_group = -1
        for m in sorted(supported, key=_group):
            g = _group(m)
            if g != last_group and any(_group(x) != g for x in supported):
                self.model_combo.addItem(f"── {titles[g]} ──", "__header__")
                hdr = self.model_combo.model().item(self.model_combo.count() - 1)
                if hdr is not None:
                    hdr.setFlags(Qt.ItemFlag.NoItemFlags)
            last_group = g
            if m.provider == "local":
                self.model_combo.addItem(f"{m.display_name} (Offline)", m.id)
            else:
                self.model_combo.addItem(m.display_name, m.id)
        if len(supported) == 0:
            self.model_combo.addItem("Add API key, CLI, or Local AI", "none")
        if prev:
            idx = self.model_combo.findData(prev)
            if idx >= 0:
                self.model_combo.setCurrentIndex(idx)
        self.model_combo.blockSignals(False)
        self._update_skills_visibility()

    def _on_model_changed(self) -> None:
        self._update_skills_visibility()
        self.update_token_estimate()
        self._prewarm_selected_cli()

    def _prewarm_selected_cli(self) -> None:
        """Starts the chosen CLI model's persistent process in the background so the first message isn't slow."""
        try:
            mid = str(self.model_combo.currentData() or "")
            if mid.startswith("cli:"):
                from app.cli_session import prewarm_async

                parts = mid.split(":", 2)
                if parts[1] in ("claude", "antigravity"):
                    prewarm_async(parts[2] if len(parts) > 2 else "", parts[1])
        except Exception:
            pass

    def _update_skills_visibility(self) -> None:
        selected_id = self.model_combo.currentData()
        selected_provider = ""
        if self.category == "chat":
            for m in SUPPORTED_MODELS + get_cli_models():
                if m.id == selected_id:
                    selected_provider = m.provider
                    break
        show_panel = False  # skills are managed only in the Plugin Store
        for sk in CLAUDE_OFFICIAL_SKILLS:
            cb = self.skill_checks.get(sk.id)
            if cb:
                cb.setVisible(selected_provider in sk.supported_providers)
        was_visible = self.skills_panel.isVisible()
        self.skills_panel.setVisible(show_panel)
        if show_panel and not was_visible:
            fade_in_widget(self.skills_panel)

    def _sync_skills(self) -> None:
        self.active_skills = [sid for sid, cb in self.skill_checks.items() if cb.isChecked()]
        save_setting_value("active_skills", json.dumps(self.active_skills))
        self._sync_plugins_page_checks()

    def _sync_sidebar_skill_checks(self) -> None:
        for sid, cb in self.skill_checks.items():
            cb.blockSignals(True)
            cb.setChecked(sid in self.active_skills)
            cb.blockSignals(False)

    def update_token_estimate(self) -> None:
        history = self.conversations.get(self.active_chat_id, [])
        est = estimate_prompt_tokens(self.prompt_input.toPlainText(), history, self.attached_context)
        selected_id = self.model_combo.currentData()
        configured: Dict[ProviderId, bool] = {
            p: bool(k.strip() or self.cli_authenticated.get(p, False))
            for p, k in self.api_keys.items()
        }
        configured["local"] = len(self.local_models) > 0
        if selected_id in ("auto", "none", None):
            chosen, _ = select_optimal_model(
                self.prompt_input.toPlainText(),
                history,
                self.category,
                configured,
                self.budgets,
                local_models=self.local_models,
                attached_files=self.attached_files,
                attached_context=self.attached_context,
                long_prompt_threshold=self.long_prompt_threshold,
            )
        else:
            chosen = next(
                (m for m in (SUPPORTED_MODELS + get_cli_models() + self.local_models) if m.id == selected_id),
                None,
            )

        if chosen:
            mode_tag = "Local Offline" if chosen.provider == "local" else chosen.display_name
            self.token_status_label.setText(f"Est. ~{est:,} tokens · {mode_tag}")
        else:
            self.token_status_label.setText(f"Est. ~{est:,} tokens")

    IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp")

    def add_files(self) -> None:
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Attach files or images", str(Path.home()),
            "All files (*);;Images (*.png *.jpg *.jpeg *.gif *.webp *.bmp)",
        )
        if paths:
            self._attach_paths(paths)

    def _attach_paths(self, paths: List[str]) -> None:
        for p in paths:
            if len(self.attachments) >= 10 or any(a["path"] == p for a in self.attachments):
                continue
            name = os.path.basename(p)
            is_image = p.lower().endswith(self.IMAGE_EXTS)
            text = ""
            if not is_image:
                try:
                    with open(p, "r", encoding="utf-8") as f:
                        text = f.read(24_000)
                except Exception:
                    text = ""  # binary (pdf, zip...) - kept as a named attachment
            try:
                size = os.path.getsize(p)
            except OSError:
                size = 0
            self.attachments.append({"path": p, "name": name, "image": is_image, "text": text, "size": size})
        self._sync_attachments()

    def _remove_attachment(self, index: int) -> None:
        if 0 <= index < len(self.attachments):
            self.attachments.pop(index)
            self._sync_attachments()

    def _clear_attachments(self) -> None:
        self.attachments.clear()
        self._sync_attachments()

    def _sync_attachments(self) -> None:
        self.attached_files = [str(a["name"]) for a in self.attachments]
        self.attached_images = [str(a["path"]) for a in self.attachments if a["image"]]
        self.attached_context = "\n\n".join(
            f"--- {a['name']} ---\n{a['text']}" for a in self.attachments if a["text"]
        )
        while self.attach_strip_layout.count():
            item = self.attach_strip_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        for i, a in enumerate(self.attachments):
            self.attach_strip_layout.addWidget(self._make_attachment_chip(i, a))
        self.attach_strip_layout.addStretch(1)
        self.attach_strip.setVisible(bool(self.attachments))
        self.update_token_estimate()

    def _make_attachment_chip(self, index: int, a: Dict[str, object]) -> QWidget:
        chip = QFrame()
        chip.setObjectName("SubtleCard")
        grid = QGridLayout(chip)
        grid.setContentsMargins(6, 6, 6, 6)
        grid.setSpacing(0)
        if a["image"]:
            pm = QPixmap(str(a["path"]))
            thumb = QLabel()
            if not pm.isNull():
                side = min(pm.width(), pm.height())
                pm = pm.copy((pm.width() - side) // 2, (pm.height() - side) // 2, side, side)
                thumb.setPixmap(pm.scaled(64, 64, Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
            else:
                thumb.setText("IMG")
            thumb.setFixedSize(64, 64)
            thumb.setToolTip(str(a["name"]))
            grid.addWidget(thumb, 0, 0)
        else:
            ext = os.path.splitext(str(a["name"]))[1].lstrip(".").upper()[:4] or "FILE"
            size = int(a.get("size", 0) or 0)
            size_txt = f"{size / 1024:.0f} KB" if size < 1_000_000 else f"{size / 1_000_000:.1f} MB"
            box = QVBoxLayout()
            box.setSpacing(2)
            nm = QLabel(str(a["name"]) if len(str(a["name"])) <= 22 else str(a["name"])[:19] + "...")
            nm.setStyleSheet("font-weight: 600; font-size: 12px;")
            meta = QLabel(f"{ext} · {size_txt}")
            meta.setObjectName("MutedLabel")
            meta.setStyleSheet("font-size: 10.5px;")
            box.addWidget(nm)
            box.addWidget(meta)
            holder = QWidget()
            holder.setLayout(box)
            holder.setMinimumSize(140, 52)
            holder.setToolTip(str(a["path"]))
            grid.addWidget(holder, 0, 0)
        x = QPushButton("\u00d7")
        x.setObjectName("GhostIconBtn")
        x.setFixedSize(20, 20)
        x.setToolTip("Remove")
        x.setCursor(Qt.CursorShape.PointingHandCursor)
        x.setStyleSheet("border-radius: 10px; font-size: 14px; font-weight: 700; padding: 0;")
        x.clicked.connect(lambda _=False, idx=index: self._remove_attachment(idx))
        grid.addWidget(x, 0, 0, Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
        return chip

    def _save_chats(self) -> None:
        save_chat_history(
            self.conversations,
            self.conversation_titles,
            self.conversation_providers,
            self.conversation_updated_at,
        )

    def reload_persisted_chats(self) -> None:
        records = load_chat_history()
        if not records:
            self.refresh_chat_list()
            return
        new_convs: Dict[str, List[ChatMessage]] = {}
        new_titles: Dict[str, str] = {}
        new_provs: Dict[str, str] = {}
        new_upd: Dict[str, float] = {}
        for rec in records:
            cid = str(rec.get("id") or uuid.uuid4().hex[:8])
            new_titles[cid] = str(rec.get("title") or "New chat")
            new_provs[cid] = str(rec.get("provider") or "")
            new_upd[cid] = float(rec.get("updated_at") or time.time())
            raw_msgs = rec.get("messages") or []
            parsed_msgs: List[ChatMessage] = []
            if isinstance(raw_msgs, list):
                for m in raw_msgs:
                    if not isinstance(m, dict):
                        continue
                    parsed_msgs.append(
                        ChatMessage(
                            role=m.get("role", "user"),  # type: ignore[arg-type]
                            content=str(m.get("content", "")),
                            model_id=m.get("model_id"),  # type: ignore[arg-type]
                            provider=m.get("provider"),  # type: ignore[arg-type]
                            tokens_used=int(m.get("tokens_used", 0) or 0),
                            handoff_note=m.get("handoff_note"),  # type: ignore[arg-type]
                            route_reason=m.get("route_reason"),  # type: ignore[arg-type]
                            image_b64=m.get("image_b64"),  # type: ignore[arg-type]
                            image_prompt=m.get("image_prompt"),  # type: ignore[arg-type]
                            timestamp=m.get("timestamp"),  # type: ignore[arg-type]
                            duration_ms=m.get("duration_ms"),  # type: ignore[arg-type]
                            process_steps=m.get("process_steps"),  # type: ignore[arg-type]
                        )
                    )
            new_convs[cid] = parsed_msgs
        if new_convs:
            self.conversations = new_convs
            self.conversation_titles = new_titles
            self.conversation_providers = new_provs
            self.conversation_updated_at = new_upd
            if self.active_chat_id not in self.conversations:
                self.active_chat_id = next(iter(self.conversations.keys()))
        self.refresh_chat_list()
        self.render_messages()

    def import_chats(self) -> None:
        from app.chat_import import import_export_file

        paths, _ = QFileDialog.getOpenFileNames(
            self, "Import ChatGPT / Claude export", str(Path.home() / "Downloads"),
            "Chat exports (*.zip *.json)",
        )
        total = 0
        errors: List[str] = []
        for path in paths:
            try:
                for title, provider, updated, msgs in import_export_file(path):
                    cid = uuid.uuid4().hex[:8]
                    self.conversations[cid] = msgs
                    self.conversation_titles[cid] = title[:80]
                    self.conversation_providers[cid] = provider
                    self.conversation_updated_at[cid] = updated or time.time()
                    total += 1
            except Exception as exc:
                errors.append(f"{Path(path).name}: {exc}")
        if total:
            self._save_chats()
            self.refresh_chat_list()
        msg = f"Imported {total} chats." if paths else ""
        if errors:
            msg += "\n" + "\n".join(errors)
        if msg:
            QMessageBox.information(self, "Import chats", msg)

    def new_chat(self) -> None:
        if self.category != "chat":
            self.switch_category("chat")
        cid = str(uuid.uuid4())[:8]
        self.conversations[cid] = []
        self.conversation_titles[cid] = "New chat"
        self.conversation_providers[cid] = ""
        self.conversation_updated_at[cid] = time.time()
        self.active_chat_id = cid
        self._clear_attachments()
        self._save_chats()
        self.refresh_chat_list()
        self.render_messages()
        self.update_token_estimate()

    def delete_chat(self, cid: str) -> None:
        self.conversations.pop(cid, None)
        self.conversation_titles.pop(cid, None)
        self.conversation_providers.pop(cid, None)
        self.conversation_updated_at.pop(cid, None)
        if not self.conversations:
            fresh = str(uuid.uuid4())[:8]
            self.conversations[fresh] = []
            self.conversation_titles[fresh] = "New chat"
            self.conversation_providers[fresh] = ""
            self.conversation_updated_at[fresh] = time.time()
            self.active_chat_id = fresh
        elif self.active_chat_id == cid:
            self.active_chat_id = next(iter(self.conversations.keys()))
        self._save_chats()
        self.refresh_chat_list()
        self.render_messages()
        self.update_token_estimate()

    def refresh_chat_list(self) -> None:
        q = self.search_input.text().strip().lower()
        self.chat_list.clear()
        sorted_cids = sorted(
            self.conversation_titles.keys(),
            key=lambda cid: float(self.conversation_updated_at.get(cid, 0.0)),
            reverse=True,
        )
        for cid in sorted_cids:
            title = self.conversation_titles.get(cid, "New chat")
            msgs = self.conversations.get(cid, [])
            prov = self.conversation_providers.get(cid, "")
            if not prov:
                for m in reversed(msgs):
                    if m.provider:
                        prov = str(m.provider)
                        break
            haystack = (title + " " + prov + " " + " ".join(m.content for m in msgs)).lower()
            if q and q not in haystack:
                continue

            ts = self.conversation_updated_at.get(cid, 0.0)
            time_lbl = datetime.fromtimestamp(ts).strftime("%b %d · %H:%M") if ts else ""
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.UserRole, cid)
            row_widget = ChatHistoryItemWidget(
                cid,
                title,
                badge=prov.upper() if prov else "",
                time_label=time_lbl,
            )
            row_widget.clicked.connect(self._on_chat_selected_id)
            row_widget.delete_requested.connect(self.delete_chat)
            item.setSizeHint(row_widget.sizeHint())
            self.chat_list.addItem(item)
            self.chat_list.setItemWidget(item, row_widget)
            if cid == self.active_chat_id:
                item.setSelected(True)

    def _on_chat_selected_id(self, cid: str) -> None:
        if self.category != "chat":
            self.switch_category("chat")
        self.active_chat_id = cid
        self.refresh_chat_list()
        self.render_messages()
        self.update_token_estimate()

    def _place_composer(self, centered: bool) -> None:
        """Texting-app layout: the composer is permanently docked at the bottom."""
        self._composer_centered = False

    def _retry_targets(self) -> List[tuple[str, str]]:
        return [
            ("claude", "Claude Sonnet 4.5"),
            ("gemini", "Gemini 4 Hydrogen"),
            ("chatgpt", "ChatGPT · GPT-4o"),
        ]

    def render_messages(self) -> None:
        while self.msg_layout.count():
            item = self.msg_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.setParent(None)
                w.deleteLater()
        self.msg_layout.addStretch(1)  # pushes the conversation to the bottom, like a messenger

        msgs = self.conversations.get(self.active_chat_id, [])
        if not msgs:
            self.greeting_label.setText(_time_greeting(self.user_display_name))
            self.empty_hero.setVisible(True)
            self.msg_scroll.setVisible(False)
            self._place_composer(centered=True)
            return

        self.empty_hero.setVisible(False)
        self.msg_scroll.setVisible(True)
        self._place_composer(centered=False)

        targets = self._retry_targets()
        sender_name = self.user_display_name.strip() or "You"
        for idx, m in enumerate(msgs):
            is_last = idx == len(msgs) - 1
            w = GlassMessageWidget(
                m,
                animate=False,
                msg_index=idx,
                font_size=self.font_size,
                show_route_badge=self.show_route_badges,
                retry_targets=targets,
                user_name=sender_name,
            )
            w.retry_requested.connect(self.retry_with_provider)
            self.msg_layout.addWidget(w)
        self.msg_column.updateGeometry()
        QTimer.singleShot(
            20,
            lambda: self.msg_scroll.verticalScrollBar().setValue(
                self.msg_scroll.verticalScrollBar().maximum()
            ),
        )

    def _append_last_message(self) -> None:
        """Adds only the newest bubble instead of rebuilding the whole conversation (much faster)."""
        msgs = self.conversations.get(self.active_chat_id, [])
        widgets_now = self.msg_layout.count() - 1  # minus the top stretch
        if not msgs or widgets_now != len(msgs) - 1 or self.empty_hero.isVisible():
            self.render_messages()
            return
        idx = len(msgs) - 1
        w = GlassMessageWidget(
            msgs[idx], animate=False, msg_index=idx, font_size=self.font_size,
            show_route_badge=self.show_route_badges, retry_targets=self._retry_targets(),
            user_name=self.user_display_name.strip() or "You",
        )
        w.retry_requested.connect(self.retry_with_provider)
        self.msg_layout.addWidget(w)
        QTimer.singleShot(
            20,
            lambda: self.msg_scroll.verticalScrollBar().setValue(self.msg_scroll.verticalScrollBar().maximum()),
        )

    def resizeEvent(self, event: object) -> None:
        super().resizeEvent(event)  # type: ignore[arg-type]
        # phone / narrow-window layout: fold the sidebar away automatically
        narrow = self.width() < 760
        if narrow and self.sidebar_expanded and not getattr(self, "_auto_collapsed", False):
            self._auto_collapsed = True
            self.toggle_sidebar()
        elif not narrow and getattr(self, "_auto_collapsed", False):
            self._auto_collapsed = False
            if not self.sidebar_expanded:
                self.toggle_sidebar()

    def _start_live_timer(self, step_txt: str) -> None:
        self._gen_started_at = time.perf_counter()
        self._current_step_text = step_txt
        self.live_status_bar.setVisible(True)
        self._update_live_timer()
        self._gen_timer.start()

    def _on_step_progress(self, step_txt: str) -> None:
        self._current_step_text = step_txt
        self._update_live_timer()

    def _update_live_timer(self) -> None:
        if not self._gen_started_at:
            return
        elapsed = time.perf_counter() - self._gen_started_at
        self.live_status_bar.setText(f"● {self._current_step_text} ({elapsed:.1f}s)")

    def _stop_live_timer(self) -> None:
        self._gen_timer.stop()
        self._gen_started_at = 0.0
        self.live_status_bar.setVisible(False)

    def retry_with_provider(self, msg_index: int, target_provider: str) -> None:
        history = self.conversations.get(self.active_chat_id, [])
        if msg_index <= 0 or msg_index >= len(history):
            return
        user_msg = next(
            (history[i] for i in range(msg_index - 1, -1, -1) if history[i].role == "user"),
            None,
        )
        if not user_msg:
            return
        target_model = next((m for m in SUPPORTED_MODELS if m.provider == target_provider), None)
        if not target_model:
            return

        self.send_btn.setText("Stop")
        self._start_live_timer(f"Retrying with {target_model.display_name}...")
        self.worker = PromptWorker(
            prompt=user_msg.content,
            history=history[:msg_index],
            category=self.category,
            api_keys=self.api_keys,
            budgets=self.budgets,
            preferred_model_id=target_model.id,
            auto_route=False,
            active_skills=self.active_skills,
            attached_files=[],
            attached_context="",
            local_models=self.local_models,
            cli_authenticated=self.cli_authenticated,
            prefer_cli_auth=self.prefer_cli_auth,
            response_style=self.response_style,
            long_prompt_threshold=self.long_prompt_threshold,
            memory_enabled=self.memory_enabled,
            memory_depth=self.memory_depth,
            memory_facts=self.memory_facts,
        )
        self.worker.step_progress.connect(self._on_step_progress)
        self.worker.partial.connect(self._on_partial)
        self.worker.activity.connect(self._on_activity)
        self.worker.finished_ok.connect(self._on_reply)
        self.worker.failed_err.connect(self._on_error)
        self.worker.start()

    def _use_suggestion(self, text: str) -> None:
        if text == "__OPEN_STUDIO__":
            self.switch_category("ai_studio")
            return
        if text == "__OPEN_LOCAL__":
            self.switch_category("local_ai")
            return
        self.prompt_input.setPlainText(text)
        self.prompt_input.setFocus()

    def _on_send_clicked(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            self._cancel_generation()
        else:
            self.send_prompt()

    def _cancel_generation(self) -> None:
        w = self.worker
        if w is not None and w.isRunning():
            for sig in (w.finished_ok, w.failed_err, w.step_progress, w.partial, w.activity):
                try:
                    sig.disconnect()
                except Exception:
                    pass
            w.cancel()
            self._old_workers.append(w)
        self._drop_stream_bubble()
        self._stop_live_timer()
        self.send_btn.setEnabled(True)
        self.send_btn.setText("Send")
        self.live_status_bar.setText("Stopped.")
        self.live_status_bar.setVisible(True)
        QTimer.singleShot(1500, lambda: self.live_status_bar.setVisible(False))

    def _on_partial(self, text: str) -> None:
        self._stream_text = text
        if not self._stream_timer.isActive():
            self._stream_timer.start()

    def _on_activity(self, line: str) -> None:
        perf.mark("ui activity", line[:80])
        """Live 'what the AI is doing' feed: researching, reading files, running commands."""
        self._activity_lines.append(line)
        del self._activity_lines[:-8]
        self._on_step_progress(line)
        if not self._stream_timer.isActive():
            self._stream_timer.start()

    def _flush_stream(self) -> None:
        if self.worker is None or not self.worker.isRunning():
            return
        if self._stream_label is None:
            frame = QFrame()
            frame.setObjectName("AssistantBubble")
            frame.setMaximumWidth(760)
            fl = QVBoxLayout(frame)
            fl.setContentsMargins(16, 12, 16, 12)
            self._activity_label = QLabel("")
            self._activity_label.setObjectName("MutedLabel")
            self._activity_label.setWordWrap(True)
            self._activity_label.setTextFormat(Qt.TextFormat.PlainText)
            fl.addWidget(self._activity_label)
            self._stream_label = QLabel("")
            self._stream_label.setWordWrap(True)
            self._stream_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
            fl.addWidget(self._stream_label)
            holder = QWidget()
            hl = QHBoxLayout(holder)
            hl.setContentsMargins(0, 4, 0, 4)
            hl.addWidget(frame)
            hl.addStretch(1)
            self._stream_holder = holder
            self.msg_layout.addWidget(holder)
        lines = self._activity_lines
        if lines:
            shown = [f"✓ {x}" for x in lines[:-1]] + [f"● {lines[-1]}" + ("" if self._stream_text else " …")]
            self._activity_label.setText("\n".join(shown))
        self._activity_label.setVisible(bool(lines))
        self._stream_label.setVisible(bool(self._stream_text))
        self._stream_label.setText(self._stream_text)
        bar = self.msg_scroll.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _drop_stream_bubble(self) -> None:
        self._stream_timer.stop()
        holder = getattr(self, "_stream_holder", None)
        if holder is not None:
            holder.setParent(None)
            holder.deleteLater()
        self._stream_holder = None
        self._stream_label = None
        self._activity_label = None
        self._activity_lines = []
        self._stream_text = ""

    def send_prompt(self) -> None:
        if self.worker is not None and self.worker.isRunning():
            return  # already generating - the button now says Stop
        text = self.prompt_input.toPlainText().strip()
        if not text:
            return
        history = self.conversations[self.active_chat_id]
        if not history:
            self.conversation_titles[self.active_chat_id] = text[:34]

        history.append(ChatMessage(role="user", content=text, timestamp=time.time()))
        self.conversation_updated_at[self.active_chat_id] = time.time()
        self.prompt_input.clear()
        self._save_chats()
        self.refresh_chat_list()
        self._append_last_message()
        self.send_btn.setText("Stop")
        self._start_live_timer("Analyzing prompt intent...")

        selected_id = self.model_combo.currentData()
        auto_route = selected_id == "auto"
        preferred = None if auto_route or selected_id == "none" else str(selected_id)

        self.worker = PromptWorker(
            prompt=text,
            history=history[:-1],
            category=self.category,
            api_keys=self.api_keys,
            budgets=self.budgets,
            preferred_model_id=preferred,
            auto_route=auto_route,
            active_skills=self.active_skills,
            attached_files=list(self.attached_files),
            attached_context=self.attached_context,
            local_models=self.local_models,
            cli_authenticated=self.cli_authenticated,
            prefer_cli_auth=self.prefer_cli_auth,
            response_style=self.response_style,
            long_prompt_threshold=self.long_prompt_threshold,
            memory_enabled=self.memory_enabled,
            memory_depth=self.memory_depth,
            memory_facts=self.memory_facts,
            attached_images=list(self.attached_images),
        )
        self._clear_attachments()  # previews disappear once sent, like a messenger
        self.worker.step_progress.connect(self._on_step_progress)
        self.worker.partial.connect(self._on_partial)
        self.worker.activity.connect(self._on_activity)
        self.worker.finished_ok.connect(self._on_reply)
        self.worker.failed_err.connect(self._on_error)
        self.worker.start()

    def _on_reply(
        self,
        text: str,
        model_id: str,
        provider: str,
        tokens: int,
        note: str,
        image_b64: str,
        image_prompt: str,
        duration_ms: int,
        steps: object,
    ) -> None:
        perf.mark("ui got reply", f"{len(text)} chars")
        self._drop_stream_bubble()
        self._stop_live_timer()
        self.send_btn.setEnabled(True)
        self.send_btn.setText("Send")
        if provider != "local":
            self.budgets.record_usage(provider, tokens)  # type: ignore[arg-type]
        self.conversation_providers[self.active_chat_id] = provider
        self.conversation_updated_at[self.active_chat_id] = time.time()
        self.conversations[self.active_chat_id].append(
            ChatMessage(
                role="assistant",
                content=text,
                model_id=model_id,
                provider=provider,  # type: ignore[arg-type]
                tokens_used=tokens,
                handoff_note=note,
                route_reason=note,
                image_b64=image_b64 or None,
                image_prompt=image_prompt or None,
                timestamp=time.time(),
                duration_ms=duration_ms,
                process_steps=steps if isinstance(steps, list) else None,
            )
        )
        self._clear_attachments()
        self._save_chats()
        self.refresh_chat_list()
        self._append_last_message()
        self.refresh_model_selector()
        self.update_token_estimate()

    def _on_error(self, msg: str) -> None:
        self._drop_stream_bubble()
        self._stop_live_timer()
        self.send_btn.setEnabled(True)
        self.send_btn.setText("Send")
        QMessageBox.warning(
            self,
            "Connect an AI Provider, CLI, or Local AI",
            f"{msg}\n\nOpen Settings -> Accounts & API Keys, CLI Tools & Auth, or install an offline model in Local AI.",
        )

    def _prewarm_claude(self) -> None:
        """Starts Claude CLI in the background so the first reply doesn't pay the start-up cost."""
        try:
            if self.cli_authenticated.get("claude"):
                from app.cli_session import prewarm_async

                prewarm_async("haiku")
        except Exception:
            pass
        self._prewarm_selected_cli()

    def _prewarm_settings(self) -> None:
        """Builds the next Settings dialog while idle so opening it is instant."""
        if getattr(self, "_settings_ready", None) is None:
            try:
                self._settings_ready = SettingsDialog(self)
            except Exception:
                self._settings_ready = None

    def open_settings(self) -> None:
        dlg = getattr(self, "_settings_ready", None)
        self._settings_ready = None
        if dlg is None:
            dlg = SettingsDialog(self)
        dlg.exec()
        dlg.deleteLater()
        QTimer.singleShot(400, self._prewarm_settings)
