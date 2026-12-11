"""An advisory display around the existing recorder, never an audio producer."""

from __future__ import annotations

import asyncio
import json
import math
import signal
import subprocess
import sys
import time

import click
from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Footer, Input, RichLog, Static

from panther_journal import cloud
from panther_journal import recording as audio


def read_json(path, maximum=65536):
    if not path.exists():
        return {}
    if path.is_symlink() or path.stat().st_size > maximum:
        raise ValueError("Unsafe or oversized status file")
    value = json.loads(path.read_text())
    if not isinstance(value, dict):
        raise ValueError("Invalid status file")
    return value


class RecorderBackend:
    """Separate processes keep capture independent of Textual and recognition latency."""

    def __init__(self, game, session, device, seconds, root, chunk_seconds, sync, live):
        self.game, self.session, self.device = game, session, device
        self.seconds, self.chunk_seconds = seconds, chunk_seconds
        self.sync, self.live = sync, live
        self.root = audio.private_folder(root, game, session)
        self.folder = None
        self.process = self.preview = self.sync_retry = None
        self.stopping = False
        self.started = time.time()
        self.ended = None

    def start(self):
        command = [
            sys.executable,
            "-m",
            "panther_journal.cli",
            "recording",
            "start",
            "--game",
            self.game,
            "--session",
            self.session,
            "--device",
            self.device,
            "--output-root",
            str(self.root),
            "--chunk-seconds",
            str(self.chunk_seconds),
        ]
        command.append("--sync" if self.sync else "--no-sync")
        if self.seconds:
            command += ["--seconds", str(self.seconds)]
        with (self.root / "controller.log").open("x") as log:
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
            )

    def stop(self):
        if self.process and self.process.poll() is None and not self.stopping:
            self.stopping = True
            try:
                self.process.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass  # It finalized between poll and the stop request.

    def resume_sync(self):
        """Kick off a one-shot sync retry after signing in if capture already stopped."""
        if not self.sync or not self.folder:
            return False
        if self.process is not None and self.process.poll() is None:
            return False  # The live --watch uploader will pick up the new session automatically.
        if self.sync_retry is not None and self.sync_retry.poll() is None:
            return False
        command = [
            sys.executable,
            "-m",
            "panther_journal.cli",
            "recording",
            "sync",
            str(self.folder),
        ]
        with (self.folder / "sync.log").open("a") as log:
            self.sync_retry = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True
            )
        return True

    def close(self):
        self.stop()
        if self.process:
            try:
                self.process.wait(timeout=45)
            except subprocess.TimeoutExpired:
                # Do not kill a controller that may be preserving its final chunk.
                click.echo(
                    f"Recorder still finalizing. Inspect {self.root}; do not delete it.", err=True
                )
        if self.preview and self.preview.poll() is None:
            try:
                self.preview.send_signal(signal.SIGINT)
            except ProcessLookupError:
                pass
            try:
                self.preview.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.preview.terminate()  # Only the read-only recognizer, never capture.

    def snapshot(self):
        if not self.folder:
            folders = list(self.root.glob("recording-*/capture.json"))
            if len(folders) == 1:
                self.folder = folders[0].parent
        running = self.process is not None and self.process.poll() is None
        if not running and self.process is not None and self.ended is None:
            self.ended = time.time()
        result = dict(
            running=running,
            stopping=self.stopping,
            folder=self.folder,
            elapsed=max(0, (self.ended or time.time()) - self.started),
            parts=0,
            synced=0,
            capture="Starting recorder…",
            backup="Disabled",
            preview="Disabled",
            text=None,
            peak=None,
            events=[],
            ready_to_exit=False,
        )
        if not self.folder:
            if not running:
                result["events"].append(
                    f"Recorder did not start. Check microphone permissions and {self.root / 'controller.log'}."
                )
            return result
        if self.live and self.preview is None and running and not self.stopping:
            command = [
                sys.executable,
                "-m",
                "panther_journal.cli",
                "recording",
                "live",
                str(self.folder),
                "--from-start",
            ]
            if not self.sync:
                command.append("--local-only")
            with (self.folder / "tui-preview.log").open("x") as log:
                self.preview = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=log,
                    start_new_session=True,
                )
        result["parts"] = len(list((self.folder / "checkpoints").glob("part-*.json")))
        for name, label in [
            ("capture-meter.json", "meter"),
            ("sync-status.json", "sync"),
            ("recording.json", "recording"),
        ]:
            try:
                result[label] = read_json(
                    self.folder / name, 2 * 1024 * 1024 if label == "recording" else 65536
                )
                if label == "recording" and result[label]:
                    audio.Recording.model_validate(result[label])
            except (OSError, ValueError):
                result[label] = {}
                result["events"].append(
                    f"Cannot read {name}; check disk access. Capture status is unknown."
                )
        meter = result["meter"]
        if (
            meter
            and isinstance(meter.get("checkedAt"), (int, float))
            and time.time() - meter["checkedAt"] <= 3
        ):
            peak = meter.get("peak")
            if isinstance(peak, (int, float)) and math.isfinite(peak) and 0 <= peak <= 1:
                result["peak"] = peak
            result["capture"] = (
                "Capturing locally"
                if running and meter.get("running")
                else "Finalizing local audio"
                if running
                else "Stopped"
            )
            if meter.get("errorCode"):
                result["events"].append(
                    f"Capture fault {meter['errorCode']}: audio may be incomplete. Inspect capture.log and run recording audit; originals retained."
                )
        else:
            result["capture"] = (
                "Capture signal unknown — meter unavailable/stale" if running else "Stopped"
            )
            if running and result["elapsed"] > 5:
                result["events"].append(
                    "Capture meter unavailable/stale. Check microphone and capture.log; recording presence is not sound-quality confirmation."
                )
        if self.sync:
            sync = result["sync"]
            result["synced"] = sync.get("partsSynced", 0)
            result["backup"] = (
                "Complete"
                if sync.get("complete") and not sync.get("error")
                else f"{result['synced']} chunks confirmed; remainder pending"
            )
            if sync.get("error"):
                result["events"].append(
                    f"Cloud backup failed ({sync['error']}). Local audio retained. Press I to sign in or check network, then sync will retry."
                )
            elif running and time.time() - sync.get("checkedAt", self.started) > 90:
                result["events"].append(
                    "Cloud backup status is stale. Check sync.log and Panther login/network; local capture continues."
                )
        if self.live:
            result["preview"] = "Starting local recognizer…"
            previews = sorted((self.folder / "live-preview").glob("*/preview.txt"))
            if len(previews) > 1:
                result["preview"] = "Multiple preview histories — selection unknown"
                result["events"].append(
                    "Multiple local preview histories exist. The dashboard will not guess which is authoritative; inspect live-preview folders. Capture is independent."
                )
            if len(previews) == 1:
                path = previews[0]
                if not path.is_symlink() and path.stat().st_size <= 32 * 1024 * 1024:
                    result["text"] = path.read_text()
                else:
                    result["events"].append(
                        "Transcript preview too large or unsafe; open the retained preview.txt directly. No source text removed."
                    )
                try:
                    status = read_json(path.parent / "status.json")
                    result["preview"] = (
                        f"{status.get('state', 'unknown')} · {status.get('chunksTranscribed', 0)} chunks; provisional"
                    )
                    if status.get("error"):
                        result["events"].append(
                            "Live transcription failed. Check tui-preview.log; capture and backup run independently."
                        )
                except (OSError, ValueError):
                    result["events"].append(
                        "Live preview status unreadable. Capture is independent; check tui-preview.log."
                    )
            if self.preview and self.preview.poll() not in {None, 0}:
                result["preview"] = "Failed — local capture unaffected"
                result["events"].append(
                    "Live worker exited with an error. Check local model/tools and tui-preview.log; restart recording live for this folder."
                )
        if not running:
            complete = result["recording"].get("status") == "complete"
            result["capture"] = (
                "Saved and finalized"
                if complete
                else "Stopped without final manifest — recovery required"
            )
            if self.process.returncode:
                result["events"].append(
                    "Recorder reported an error. Preserve this folder; inspect controller.log/capture.log and run recording recover then audit."
                )
            if complete and result["parts"] != len(result["recording"]["parts"]):
                result["events"].append(
                    "Final manifest and saved chunk counts disagree. Preserve this folder and run recording audit before closing."
                )
            result["unsynced"] = max(0, result["parts"] - result["synced"])
            # A stopped process or zero pending chunks alone is not completion.
            result["ready_to_exit"] = bool(
                complete
                and self.process.returncode == 0
                and result["parts"] == len(result["recording"]["parts"])
                and not result["events"]
                and (
                    not self.sync
                    or (
                        result["sync"].get("complete") is True
                        and not result["sync"].get("error")
                        and result["synced"] == result["parts"]
                    )
                )
            )
        return result


class LoginScreen(ModalScreen[dict | None]):
    """In-TUI Panther sign-in modal; never interrupts capture or stores passwords."""

    CSS = """
    LoginScreen { align: center middle; background: rgba(6, 12, 9, 0.78); }
    #login-dialog {
        width: 60; max-width: 92%; height: auto; padding: 1 2;
        background: #16221b; border: round #e9c96b;
    }
    #login-title { color: #e9c96b; text-style: bold; margin-bottom: 1; }
    #login-note { color: #b8c5ba; margin-bottom: 1; }
    .login-label { color: #edf2e9; margin-top: 1; }
    #login-status { color: #e69b76; height: auto; margin-top: 1; }
    #login-buttons { height: auto; margin-top: 1; }
    .hidden { display: none; }
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(
        self,
        *,
        initial_username: str = "",
        begin_login=cloud.begin_login,
        complete_challenge=cloud.complete_login_challenge,
    ):
        super().__init__()
        self.initial_username = initial_username or ""
        self._begin_login = begin_login
        self._complete_challenge = complete_challenge
        self.pending = None
        self.busy = False

    def compose(self) -> ComposeResult:
        with Vertical(id="login-dialog"):
            yield Static("Sign in to Panther", id="login-title", markup=False)
            yield Static(
                "Local audio capture continues in the background while you sign in. "
                "Session tokens are saved to your OS credential store, never your password.",
                id="login-note",
                markup=False,
            )
            with Vertical(id="credentials-step"):
                yield Static("Username", classes="login-label", markup=False)
                yield Input(value=self.initial_username, placeholder="Panther username", id="login-username")
                yield Static("Password", classes="login-label", markup=False)
                yield Input(placeholder="Password", password=True, id="login-password")
            with Vertical(id="challenge-step", classes="hidden"):
                yield Static("Authenticator code", id="challenge-label", classes="login-label", markup=False)
                yield Input(placeholder="6-digit code", password=True, id="challenge-answer")
                yield Static("Confirm new password", id="challenge-confirm-label", classes="login-label hidden", markup=False)
                yield Input(placeholder="Confirm new password", password=True, id="challenge-confirm", classes="hidden")
            yield Static("", id="login-status", markup=False)
            with Horizontal(id="login-buttons"):
                yield Button("Sign in", id="login-submit", variant="primary")
                yield Button("Cancel", id="login-cancel")

    def on_mount(self):
        target = "#login-password" if self.initial_username else "#login-username"
        self.query_one(target, Input).focus()

    def _clear_secrets(self):
        for widget_id in ("#login-password", "#challenge-answer", "#challenge-confirm"):
            self.query_one(widget_id, Input).value = ""

    def _set_busy(self, busy: bool, status: str = ""):
        self.busy = busy
        for widget_id in ("#login-submit", "#login-cancel"):
            self.query_one(widget_id, Button).disabled = busy
        if status:
            self.query_one("#login-status", Static).update(Text(status))

    def _show_challenge(self, pending: dict):
        self.pending = pending
        self._clear_secrets()
        self.query_one("#credentials-step").add_class("hidden")
        self.query_one("#challenge-step").remove_class("hidden")
        challenge = pending["challenge"]
        confirm_label = self.query_one("#challenge-confirm-label")
        confirm_input = self.query_one("#challenge-confirm", Input)
        answer_input = self.query_one("#challenge-answer", Input)
        if challenge == "SOFTWARE_TOKEN_MFA":
            self.query_one("#challenge-label", Static).update(Text("Authenticator code"))
            answer_input.placeholder = "6-digit authenticator code"
            confirm_label.add_class("hidden")
            confirm_input.add_class("hidden")
            self.query_one("#login-submit", Button).label = "Verify"
            self.query_one("#login-status", Static).update(Text("Enter your 6-digit authenticator code."))
        else:
            self.query_one("#challenge-label", Static).update(Text("New password"))
            answer_input.placeholder = "New password (16+ chars)"
            confirm_label.remove_class("hidden")
            confirm_input.remove_class("hidden")
            self.query_one("#login-submit", Button).label = "Set password"
            self.query_one("#login-status", Static).update(Text("A new password is required to finish signing in."))
        answer_input.focus()

    def action_cancel(self):
        if self.busy:
            return
        self._clear_secrets()
        self.pending = None
        self.dismiss(None)

    def on_input_submitted(self, event: Input.Submitted):
        if event.input.id == "login-username":
            self.query_one("#login-password", Input).focus()
            return
        if event.input.id == "challenge-answer" and self.pending and self.pending.get("challenge") == "NEW_PASSWORD_REQUIRED":
            self.query_one("#challenge-confirm", Input).focus()
            return
        asyncio.create_task(self._submit())

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "login-cancel":
            self.action_cancel()
        elif event.button.id == "login-submit":
            asyncio.create_task(self._submit())

    async def _submit(self):
        if self.busy:
            return
        if self.pending is None:
            username = self.query_one("#login-username", Input).value.strip()
            password = self.query_one("#login-password", Input).value
            if not username or not password:
                self.query_one("#login-status", Static).update(Text("Enter both your username and password."))
                return
            self.query_one("#login-password", Input).value = ""
            self._set_busy(True, "Signing in to Panther…")
            try:
                result = await asyncio.to_thread(self._begin_login, username, password)
            except click.ClickException as error:
                self._set_busy(False, error.message)
                self.query_one("#login-password", Input).focus()
                return
            finally:
                del password
        else:
            answer = self.query_one("#challenge-answer", Input).value
            if self.pending.get("challenge") == "NEW_PASSWORD_REQUIRED":
                confirm = self.query_one("#challenge-confirm", Input).value
                if answer != confirm:
                    self._clear_secrets()
                    self.query_one("#login-status", Static).update(Text("Passwords do not match. Try again."))
                    self.query_one("#challenge-answer", Input).focus()
                    return
                del confirm
            self._clear_secrets()
            if not answer.strip():
                self.query_one("#login-status", Static).update(Text("Enter the requested verification value."))
                self.query_one("#challenge-answer", Input).focus()
                return
            self._set_busy(True, "Verifying…")
            try:
                result = await asyncio.to_thread(self._complete_challenge, self.pending, answer)
            except click.ClickException as error:
                self._set_busy(False, error.message)
                self.query_one("#challenge-answer", Input).focus()
                return
            finally:
                del answer

        if result.get("status") == "challenge":
            self._set_busy(False)
            self._show_challenge(result)
            return

        self._clear_secrets()
        self.pending = None
        self.dismiss({"username": result.get("username", "")})


class RecordingApp(App):
    TITLE = "Panther · recording den"
    CSS = """
    Screen { background: #101914; color: #edf2e9; }
    #body { height: 1fr; padding: 0 1; }
    #identity { height: auto; padding: 1; color: #e9c96b; border: round #697e60; }
    #auth-banner {
        display: none; height: auto; padding: 0 1; margin-bottom: 1;
        background: #3a1f16; color: #ffd9c7; border: round #e67e55;
    }
    #auth-banner.visible { display: block; }
    #health { height: auto; padding: 0 1; border: round #697e60; }
    #transcript { min-height: 8; height: 14; border: round #e9c96b; }
    #events { height: 7; min-height: 4; border: round #e69b76; }
    #actions { height: auto; padding: 0 1; }
    Button { margin: 0 1 0 0; }
    #login.hidden { display: none; }
    #summary { height: auto; color: #e9c96b; }
    #exit-status { height: auto; padding: 0 1; color: #e9c96b; }
    """
    BINDINGS = [
        Binding("ctrl+c", "stop", "Stop safely", priority=True),
        Binding("s", "stop", "Stop"),
        Binding("i", "login", "Sign in"),
        Binding("l", "live", "Return to live"),
        Binding("q", "quit", "Stop / exit"),
        Binding("h", "help", "Help"),
    ]

    def __init__(
        self,
        backend,
        *,
        reduced_motion=False,
        auth_checker=cloud.check_session_status,
        begin_login=cloud.begin_login,
        complete_challenge=cloud.complete_login_challenge,
    ):
        super().__init__()
        self.backend, self.reduced_motion = backend, reduced_motion
        self._auth_checker = auth_checker
        self._begin_login = begin_login
        self._complete_challenge = complete_challenge
        self.latest, self.transcript = {}, ""
        self.seen_events = set()
        self.polling = False
        self.following = True
        self.tick = 0
        self.exit_when_ready = False
        self.auth_state = "checking" if backend.sync else "disabled"
        self.auth_username = ""
        self.auth_message = ""
        self.auth_checking = False
        self._last_sync_error = None

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="body"):
            yield Static(id="identity", markup=False)
            yield Static("", id="auth-banner", markup=False)
            yield Static("Starting independent recorder…", id="health", markup=False)
            yield RichLog(id="transcript", wrap=True, markup=False, auto_scroll=True)
            yield RichLog(id="events", wrap=True, markup=False, auto_scroll=True)
            yield Static(id="summary", markup=False)
        # The safety controls stay outside the scrollable body at every size.
        yield Static("", id="exit-status", markup=False)
        with Horizontal(id="actions"):
            yield Button("Stop & save", id="stop", variant="warning")
            yield Button(
                "Sign in",
                id="login",
                variant="primary",
                classes="" if self.backend.sync else "hidden",
            )
        yield Footer()

    def on_mount(self):
        self.query_one(
            "#transcript"
        ).border_title = "Live transcript · provisional · entire history"
        self.query_one("#events").border_title = "Persistent events & recovery"
        self.query_one("#identity", Static).update(
            Text(
                f" /\\_/\\  PANTHER · recording den\n( o.o )  {self.backend.game} / {self.backend.session}\n > ^ <   Microphone: {self.backend.device}"
            )
        )
        self.backend.start()
        if self.backend.sync:
            asyncio.create_task(self.check_auth())
        self.set_interval(0.5, self.refresh_status)

    def _apply_auth_ui(self):
        banner = self.query_one("#auth-banner", Static)
        login_btn = self.query_one("#login", Button)
        if not self.backend.sync or self.auth_state == "signed_in":
            banner.remove_class("visible")
            login_btn.add_class("hidden")
            return
        if self.auth_state == "signed_out":
            banner.update(
                Text(
                    "⚠ Not signed in to Panther — cloud backup will fail until you sign in. "
                    "Local capture continues. Press I or click Sign in."
                )
            )
            banner.add_class("visible")
            login_btn.remove_class("hidden")
        elif self.auth_state == "unavailable":
            detail = f" ({self.auth_message})" if self.auth_message else ""
            banner.update(
                Text(
                    f"⚠ Could not verify Panther login{detail}. Local capture continues; press I to sign in or check network."
                )
            )
            banner.add_class("visible")
            login_btn.remove_class("hidden")
        else:
            banner.remove_class("visible")
            login_btn.remove_class("hidden")

    async def check_auth(self):
        if not self.backend.sync or self.auth_checking:
            return
        self.auth_checking = True
        try:
            result = await asyncio.to_thread(self._auth_checker)
        except Exception as error:
            result = {
                "state": "unavailable",
                "username": self.auth_username or None,
                "message": f"Login check failed ({type(error).__name__}).",
            }
        finally:
            self.auth_checking = False
        self.auth_state = result.get("state") or "unavailable"
        self.auth_username = result.get("username") or self.auth_username
        self.auth_message = result.get("message") or ""
        self._apply_auth_ui()
        if self.auth_state == "signed_out":
            self.add_event(
                "Not signed in to Panther. Cloud backup will fail until you sign in; local capture continues. Press I or click Sign in."
            )
        elif self.auth_state == "unavailable":
            self.add_event(
                f"Could not verify Panther login ({self.auth_message}). Local capture continues; press I to sign in or check network."
            )

    def action_login(self):
        if not self.backend.sync:
            self.add_event("Cloud sync is disabled (--no-sync); sign-in is not needed for local-only capture.")
            return
        if isinstance(self.screen, LoginScreen):
            return
        self.push_screen(
            LoginScreen(
                initial_username=self.auth_username,
                begin_login=self._begin_login,
                complete_challenge=self._complete_challenge,
            ),
            self._after_login,
        )

    def _after_login(self, result: dict | None):
        if not result:
            return
        self.auth_state = "signed_in"
        self.auth_username = result.get("username") or self.auth_username
        self.auth_message = f"Signed in as {self.auth_username}." if self.auth_username else "Signed in."
        self._apply_auth_ui()
        resumed = False
        if hasattr(self.backend, "resume_sync"):
            try:
                resumed = self.backend.resume_sync()
            except OSError:
                resumed = False
        who = f" as {self.auth_username}" if self.auth_username else ""
        if resumed:
            self.add_event(f"Signed in to Panther{who}. Resumed cloud backup for this recording.")
        else:
            self.add_event(f"Signed in to Panther{who}. Cloud backup will pick up automatically on its next pass.")

    async def refresh_status(self):
        if self.polling:
            return
        self.polling = True
        try:
            snapshot = await asyncio.to_thread(self.backend.snapshot)
            self.draw(snapshot)
        except Exception as error:
            self.add_event(
                f"Dashboard status unavailable ({type(error).__name__}). Recorder is independent; inspect the private folder. Stop safely with S."
            )
        finally:
            self.polling = False

    def add_event(self, message):
        if message not in self.seen_events:
            self.seen_events.add(message)
            self.query_one("#events", RichLog).write(Text(message))

    def draw(self, status):
        self.latest = status
        self.tick += 1
        sync_error = status.get("sync", {}).get("error") if self.backend.sync else None
        if sync_error and sync_error != self._last_sync_error:
            self._last_sync_error = sync_error
            if self.auth_state == "signed_in":
                asyncio.create_task(self.check_auth())
        elif not sync_error:
            self._last_sync_error = None
        indicator = "●" if self.reduced_motion or self.tick % 2 else "○"
        minutes, seconds = divmod(int(status["elapsed"]), 60)
        peak = status.get("peak")
        level = (
            "Unavailable (not proof of silence)"
            if peak is None
            else f"{'▰' * round(peak * 16):▱<16} peak {20 * math.log10(max(peak, 1e-6)):.1f} dBFS"
        )
        recording = (
            f"{indicator} RECORDING"
            if status["running"]
            and not status["stopping"]
            and status["capture"] == "Capturing locally"
            else "FINALIZING"
            if status["running"] and status["stopping"]
            else "CAPTURE UNCONFIRMED"
            if status["running"]
            else "STOPPED"
        )
        cloud_line = status["backup"]
        if self.backend.sync and status["backup"] != "Complete":
            if self.auth_state == "signed_out":
                cloud_line = f"Not signed in — press I to sign in ({status['backup']})"
            elif self.auth_state == "checking":
                cloud_line = f"Checking login… ({status['backup']})"
            elif self.auth_state == "signed_in" and self.auth_username:
                cloud_line = f"{status['backup']} (signed in as {self.auth_username})"
        self.query_one("#health", Static).update(
            Text(
                f"{recording} · {minutes:02}:{seconds:02}\nLocal: {status['capture']} · {status['parts']} FLAC chunks saved\n"
                f"Level: {level} (not a quality check)\nCloud: {cloud_line}\nTranscript: {status['preview']}"
            )
        )
        log = self.query_one("#transcript", RichLog)
        text = status.get("text")
        if text is not None and text != self.transcript:
            following = self.following and log.is_vertical_scroll_end
            offset = log.scroll_y
            anchor = log.lines[min(int(offset), len(log.lines) - 1)].text if log.lines else None
            log.auto_scroll = following
            # Backfill can insert earlier entries. Re-render the complete retained view,
            # preserving reading position instead of dropping the beginning.
            log.clear()
            for line in text.splitlines():
                log.write(Text(line), scroll_end=following)
            if not following:

                def restore_position():
                    matches = [i for i, line in enumerate(log.lines) if line.text == anchor]
                    log.scroll_to(
                        y=min(matches, key=lambda i: abs(i - offset)) if matches else offset,
                        animate=False,
                    )

                self.call_after_refresh(restore_position)
                self.following = False
            self.transcript = text
        for message in status["events"]:
            self.add_event(message)
        if self.exit_when_ready:
            stop = self.query_one("#stop", Button)
            stop.disabled = True
            stop.label = "Saving…"
            message = (
                "Finalizing audio — this window will close when ready."
                if status["running"]
                else "Waiting for cloud backup — this window will close when ready."
            )
            if not status["running"] and not status.get("ready_to_exit") and (
                status["events"] or status["capture"] != "Saved and finalized"
            ):
                if self.backend.sync and self.auth_state == "signed_out":
                    message = "Not signed in — press I to sign in and upload, or Q to exit without deleting audio."
                else:
                    message = "Could not finish safely. Check recovery details above; Q exits without deleting audio."
            self.query_one("#exit-status", Static).update(Text(message))
            if status.get("ready_to_exit"):
                self.exit()
        if not status["running"]:
            self.query_one("#stop", Button).disabled = True
            folder = status.get("folder") or self.backend.root
            unsynced = status.get("unsynced", status["parts"])
            self.query_one("#summary", Static).update(
                Text(
                    f"Local folder: {folder}\n{status['parts']} saved chunks · {unsynced} not yet confirmed in cloud. "
                    f"Cloud set finalized: {'yes' if status.get('sync', {}).get('complete') else 'no'}.\n"
                    f"Resume backup: panther recording sync '{folder}'\nPress Q to exit. Originals are never deleted."
                )
            )

    def action_stop(self):
        if isinstance(self.screen, LoginScreen):
            self.screen.action_cancel()
        self.exit_when_ready = True
        self.query_one("#exit-status", Static).update(
            "Saving audio and checking backup — this window will close when ready."
        )
        self.backend.stop()
        self.add_event(
            "Stop requested. This window will close after verified local saving and, when enabled, completed cloud backup. Errors keep it open."
        )

    def action_quit(self):
        if self.latest.get("running", True):
            self.action_stop()
        else:
            self.exit()

    def action_live(self):
        self.following = True
        log = self.query_one("#transcript", RichLog)
        log.auto_scroll = True
        log.scroll_end(animate=False)

    def action_help(self):
        self.add_event(
            "S / Ctrl+C: stop, save and exit automatically when ready; Q: stop first, or exit a stopped recording without waiting for backup. I: sign in to Panther without stopping capture. L: return to live. Tab: change focus; arrows/PageUp/PageDown: read history. Recording, backup and provisional transcription are separate. No animation: --reduced-motion."
        )

    def on_button_pressed(self, event: Button.Pressed):
        if event.button.id == "stop":
            self.action_stop()
        elif event.button.id == "login":
            self.action_login()


def launch(game, session, device, seconds, root, chunk_seconds, sync, live, reduced_motion):
    if sys.platform != "darwin" or not device or ":" in device or device.startswith("--"):
        raise click.ClickException("Choose an exact macOS microphone device.")
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise click.ClickException("--tui needs an interactive terminal; omit it for scripts.")
    for name in ("ffmpeg", "ffprobe", "flac"):
        audio.executable(name)
    from panther_journal.native_capture import binary

    binary()
    backend = RecorderBackend(game, session, device, seconds, root, chunk_seconds, sync, live)
    try:
        RecordingApp(backend, reduced_motion=reduced_motion).run()
    finally:
        backend.close()
        click.echo(
            f"Recording files and controller log retained in: {backend.folder or backend.root}"
        )
