"""Dialogs: scheduling, editing, publishing confirmation and Threads OAuth."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from PySide6.QtCore import QDate, QDateTime, QTime, Qt, QThreadPool, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDateTimeEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ..integrations.oauth import (
    DEFAULT_REDIRECT_URI,
    DEFAULT_SCOPES,
    LocalOAuthServer,
    OAuthCallback,
    OAuthCancelled,
    OAuthError,
    OAuthStateGuard,
    normalize_redirect_uri,
    parse_callback_url,
)
from ..integrations.threads_api import ThreadsAPI, expiration_from_payload, redact_secrets
from ..utils import as_utc, local_str, utcnow
from .widgets import Badge, Worker

_SECRET_NAMES = (
    "openai_api_key",
    "threads_access_token",
    "threads_refresh_token",
    "threads_app_secret",
)


class ScheduleDialog(QDialog):
    def __init__(
        self,
        text: str,
        *,
        default: datetime | None = None,
        manual: bool = True,
        parent=None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Запланировать публикацию")
        self.setMinimumWidth(500)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        layout.setSpacing(14)
        title = QLabel("Когда опубликовать?")
        title.setObjectName("h2")
        layout.addWidget(title)
        preview = QLabel(text[:420] + ("…" if len(text) > 420 else ""))
        preview.setObjectName("muted")
        preview.setWordWrap(True)
        preview.setStyleSheet(
            "background:#12100f;border:1px solid #2d2823;border-radius:10px;padding:12px;"
        )
        layout.addWidget(preview)

        form_host = QWidget()
        form = QFormLayout(form_host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        self.datetime = QDateTimeEdit()
        self.datetime.setCalendarPopup(True)
        self.datetime.setDisplayFormat("dd.MM.yyyy HH:mm")
        initial = default or (utcnow() + timedelta(hours=1))
        # Stored values are naive UTC; show them as local wall-clock time.
        local = initial.replace(tzinfo=timezone.utc).astimezone()
        qdt = QDateTime(
            QDate(local.year, local.month, local.day),
            QTime(local.hour, local.minute),
        )
        self.datetime.setDateTime(qdt if qdt.isValid() else QDateTime.currentDateTime())
        form.addRow("Дата и время:", self.datetime)
        layout.addWidget(form_host)

        self.manual = QCheckBox("Требовать ручное подтверждение в момент публикации")
        self.manual.setChecked(manual)
        layout.addWidget(self.manual)
        hint = QLabel(
            "По умолчанию очередь остановится за мгновение до отправки и попросит "
            "подтвердить пост. Автопубликация включается в настройках."
        )
        hint.setObjectName("small")
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("В очередь")
        buttons.button(QDialogButtonBox.StandardButton.Ok).setObjectName("primary")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept)
        layout.addWidget(buttons)

    def _accept(self) -> None:
        if self.scheduled_at_utc() <= utcnow():
            QMessageBox.warning(self, "Дата в прошлом", "Выберите будущую дату публикации.")
            return
        self.accept()

    def scheduled_at_utc(self) -> datetime:
        value = self.datetime.dateTime().toPython()
        if value.tzinfo is None:
            # QDateTime is local wall clock by default.
            return value.astimezone().astimezone(timezone.utc).replace(tzinfo=None)
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    @property
    def requires_manual_approval(self) -> bool:
        return self.manual.isChecked()


class EditTextDialog(QDialog):
    def __init__(self, text: str, title: str = "Редактировать пост", parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumSize(560, 380)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 20, 22, 18)
        title_label = QLabel(title)
        title_label.setObjectName("h2")
        layout.addWidget(title_label)
        self.editor = QTextEdit()
        self.editor.setPlainText(text)
        self.editor.setMinimumHeight(190)
        layout.addWidget(self.editor, 1)
        self.counter = QLabel()
        self.counter.setObjectName("small")
        layout.addWidget(self.counter)
        self.editor.textChanged.connect(self._update_counter)
        self._update_counter()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Save
        )
        buttons.button(QDialogButtonBox.StandardButton.Save).setText("Сохранить")
        buttons.button(QDialogButtonBox.StandardButton.Save).setObjectName("primary")
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self._accept)
        layout.addWidget(buttons)

    def _update_counter(self) -> None:
        length = len(self.editor.toPlainText())
        self.counter.setText(f"{length} / 500 символов")
        self.counter.setStyleSheet("color:#ef8a87;" if length > 500 else "color:#8f867b;")

    def _accept(self) -> None:
        text = self.text().strip()
        if not text:
            QMessageBox.warning(self, "Пустой текст", "Текст не может быть пустым.")
            return
        if len(text) > 500:
            QMessageBox.warning(self, "Слишком длинный текст", "Threads принимает до 500 символов.")
            return
        self.accept()

    def text(self) -> str:
        return self.editor.toPlainText()


def confirm_publish(parent: QWidget, text: str, *, demo: bool = False) -> bool:
    box = QMessageBox(parent)
    box.setWindowTitle("Подтвердить публикацию")
    box.setIcon(QMessageBox.Icon.Question)
    prefix = "ДЕМО-РЕЖИМ: публикация будет имитирована, не отправлена в Threads.\n\n" if demo else ""
    box.setText(prefix + "Опубликовать этот пост сейчас?")
    box.setInformativeText(text[:700] + ("…" if len(text) > 700 else ""))
    box.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel)
    box.button(QMessageBox.StandardButton.Yes).setText("Опубликовать")
    box.button(QMessageBox.StandardButton.Cancel).setText("Отмена")
    return box.exec() == QMessageBox.StandardButton.Yes


class OAuthDialog(QDialog):
    """Authorization through Meta's official OAuth window.

    The app secret is used for the token exchange only and is never persisted.
    The resulting long-lived access token is stored in the OS keyring.
    """

    def __init__(self, context, parent=None) -> None:
        super().__init__(parent)
        self.context = context
        self._server: LocalOAuthServer | None = None
        self._worker: Worker | None = None
        self._states = OAuthStateGuard()
        self._torn_down = False
        self._pending_redirect_uri: str | None = None
        # If the dialog is destroyed without close()/reject(), silence the
        # worker before the C++ object disappears.
        self.destroyed.connect(lambda *_: self._teardown())
        self.setWindowTitle("Подключение Threads через Meta")
        self.setMinimumWidth(620)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 22, 24, 20)
        layout.setSpacing(12)
        title = QLabel("Вход через официальный Threads API")
        title.setObjectName("h2")
        layout.addWidget(title)
        description = QLabel(
            "Нужно создать приложение типа Threads в Meta for Developers. "
            "Укажите Threads App ID и App Secret, добавьте redirect URI в список "
            "разрешённых. Секрет используется только для обмена кода на токен и "
            "не сохраняется на диск."
        )
        description.setObjectName("muted")
        description.setWordWrap(True)
        layout.addWidget(description)

        form_host = QWidget()
        form = QFormLayout(form_host)
        form.setContentsMargins(0, 0, 0, 0)
        form.setSpacing(10)
        self.client_id = QLineEdit()
        self.client_id.setPlaceholderText("Threads App ID")
        self.client_id.setText(str(context.secrets.get("threads_app_id") or ""))
        self.client_secret = QLineEdit()
        self.client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.client_secret.setPlaceholderText(
            "App Secret — не сохраняется (или THREADS_APP_SECRET)"
        )
        self.redirect_uri = QLineEdit(DEFAULT_REDIRECT_URI)
        form.addRow("Threads App ID:", self.client_id)
        form.addRow("App Secret:", self.client_secret)
        form.addRow("Redirect URI:", self.redirect_uri)
        layout.addWidget(form_host)

        scopes = QLabel("Запрашиваемые права: " + ", ".join(DEFAULT_SCOPES))
        scopes.setObjectName("small")
        scopes.setWordWrap(True)
        layout.addWidget(scopes)

        row = QHBoxLayout()
        self.start_button = QPushButton("Открыть окно Meta")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self._start_browser)
        row.addWidget(self.start_button)
        self.manual_button = QPushButton("Ссылка для ручного входа")
        self.manual_button.clicked.connect(self._prepare_manual_authorize)
        row.addWidget(self.manual_button)
        row.addStretch()
        layout.addLayout(row)

        self.status = QLabel("Ожидание.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

        self.manual_authorize_url = QLineEdit()
        self.manual_authorize_url.setReadOnly(True)
        self.manual_authorize_url.setPlaceholderText(
            "Ссылка авторизации для ручного режима появится здесь"
        )
        layout.addWidget(self.manual_authorize_url)

        self.manual_uri = QLineEdit()
        self.manual_uri.setPlaceholderText("Если браузер не вернулся: вставьте URL перенаправления сюда")
        layout.addWidget(self.manual_uri)
        manual_row = QHBoxLayout()
        self.manual_exchange_button = QPushButton("Подключить по URL")
        self.manual_exchange_button.clicked.connect(self._exchange_manual_uri)
        manual_row.addWidget(self.manual_exchange_button)
        manual_row.addStretch()
        layout.addLayout(manual_row)

        footer = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        footer.rejected.connect(self.reject)
        layout.addWidget(footer)
        # Qt can show this dialog at minimumSizeHint (with word-wrapped labels
        # at their narrowest height) and compress the form fields to ~20 px,
        # clipping their text.  Keep the full height required by the content.
        self.setMinimumHeight(self.sizeHint().height())

    # --------------------------------------------------------- worker lifecycle
    @staticmethod
    def _disconnect_worker(worker: Worker) -> None:
        for signal in (
            worker.signals.result,
            worker.signals.error,
            worker.signals.done,
        ):
            try:
                signal.disconnect()
            except (RuntimeError, TypeError):
                pass

    def _stop_server(self) -> None:
        server = self._server
        self._server = None
        if server is not None:
            # Sets the cancel event (releasing the waiting worker) and closes
            # the localhost listener without joining the worker on the UI thread.
            server.cancel()

    def _cancel_worker(self) -> None:
        worker = self._worker
        self._worker = None
        if worker is not None:
            # Disconnect first: a callback that is already in flight must not
            # touch this dialog after it has been closed or destroyed.
            self._disconnect_worker(worker)
        self._stop_server()

    def _teardown(self) -> None:
        self._torn_down = True
        self._cancel_worker()

    def _reset_flow(self) -> None:
        """Abandon any previous attempt and invalidate its state/callback."""
        self._cancel_worker()
        self._states.reset()
        self._pending_redirect_uri = None

    def _secret_values(self, *extra: str) -> tuple[str, ...]:
        values: list[str] = []
        for name in _SECRET_NAMES:
            try:
                value = self.context.secrets.get(name)
            except Exception:  # noqa: BLE001 - optional secret source
                continue
            if value:
                values.append(str(value))
        try:
            field_secret = self.client_secret.text().strip()
        except Exception:  # noqa: BLE001 - widget may be gone
            field_secret = ""
        if field_secret:
            values.append(field_secret)
        for value in extra:
            if value:
                values.append(str(value))
        return tuple(dict.fromkeys(values))

    def _redact(self, text: str, *extra: str) -> str:
        return redact_secrets(text, *self._secret_values(*extra))

    def _start_worker(
        self, fn, *args, secret_values: tuple[str, ...] = ()
    ) -> None:
        worker = Worker(
            fn, *args, secret_values=self._secret_values(*secret_values)
        )
        self._worker = worker
        worker.signals.result.connect(self._success)
        worker.signals.error.connect(self._error)
        worker.signals.done.connect(self._worker_finished)
        self._set_buttons_busy(True)
        QThreadPool.globalInstance().start(worker)

    def _set_buttons_busy(self, busy: bool) -> None:
        self.start_button.setEnabled(not busy)
        self.manual_button.setEnabled(not busy)
        self.manual_exchange_button.setEnabled(not busy)

    def _worker_finished(self) -> None:
        self._worker = None
        self._stop_server()
        if self._torn_down:
            return
        self._set_buttons_busy(False)

    # ------------------------------------------------------------------ oauth
    def _credentials(self) -> tuple[str, str] | None:
        client_id = self.client_id.text().strip()
        secret = self.client_secret.text().strip()
        if not secret:
            # THREADS_APP_SECRET is an explicit read-only fallback; the value
            # is used for this exchange only and is never written back.
            try:
                secret = str(
                    self.context.secrets.get("threads_app_secret") or ""
                ).strip()
            except Exception:  # noqa: BLE001 - optional secret source
                secret = ""
        if not client_id or not secret:
            QMessageBox.warning(
                self,
                "Нужны данные",
                "Введите Threads App ID и App Secret или задайте THREADS_APP_SECRET.",
            )
            return None
        scopes = DEFAULT_SCOPES
        try:
            self.context.secrets.set("threads_app_id", client_id)
        except Exception:
            pass
        return client_id, secret

    def _redirect_uri(self) -> str | None:
        try:
            return normalize_redirect_uri(self.redirect_uri.text())
        except ValueError as exc:
            QMessageBox.warning(
                self, "Некорректный redirect URI", str(exc)
            )
            return None

    def _prepare_manual_authorize(self) -> str | None:
        """Create a fresh state and authorize URL without starting a listener."""
        credentials = self._credentials()
        if not credentials:
            return None
        client_id, _secret = credentials
        redirect_uri = self._redirect_uri()
        if not redirect_uri:
            return None
        self._reset_flow()
        state = self._states.issue()
        self._pending_redirect_uri = redirect_uri
        url = ThreadsAPI.build_authorize_url(
            client_id=client_id,
            redirect_uri=redirect_uri,
            scopes=DEFAULT_SCOPES,
            state=state,
        )
        self.manual_authorize_url.setText(url)
        self.manual_authorize_url.setCursorPosition(0)
        self.status.setObjectName("muted")
        self.status.setText(
            "Ссылка готова. Откройте её в браузере, войдите и вставьте полный "
            "URL перенаправления в поле ниже."
        )
        self.manual_uri.setFocus()
        return url

    def _start_browser(self) -> None:
        if self._torn_down:
            return
        credentials = self._credentials()
        if not credentials:
            return
        client_id, secret = credentials
        redirect_uri = self._redirect_uri()
        if not redirect_uri:
            return
        if redirect_uri != DEFAULT_REDIRECT_URI:
            QMessageBox.warning(
                self,
                "Нестандартный redirect URI",
                "Встроенный локальный сервер умеет принимать только "
                f"{DEFAULT_REDIRECT_URI}. Для другого URI используйте "
                "ссылку и обмен кода вручную.",
            )
            return
        self._reset_flow()
        state = self._states.issue()
        server = LocalOAuthServer(state=state)
        try:
            server.start()
        except OSError as exc:
            self._states.reset()
            QMessageBox.warning(
                self,
                "Порт занят",
                f"Не удалось запустить локальный обработчик: "
                f"{self._redact(str(exc))}. "
                "Закройте приложение, использующее порт 8765, или используйте "
                "ручную авторизацию.",
            )
            return
        self._server = server
        url = server.authorize_url(client_id)
        self.status.setObjectName("muted")
        self.status.setText("Браузер открыт. Завершите вход в Threads и разрешите доступ.")
        QDesktopServices.openUrl(QUrl(url))
        self._start_worker(
            self._wait_and_exchange,
            client_id,
            secret,
            redirect_uri,
            secret_values=(secret,),
        )

    def _wait_and_exchange(self, client_id: str, secret: str, redirect_uri: str) -> str:
        server = self._server
        if server is None:
            raise OAuthCancelled("Ожидание входа отменено.")
        # LocalOAuthServer.wait() polls its cancel event, so closing the dialog
        # releases this worker promptly instead of blocking until the timeout.
        callback = server.wait()
        code = self._consume_callback(callback)
        return self._exchange(code, client_id, secret, redirect_uri)

    def _consume_callback(self, callback: OAuthCallback) -> str:
        try:
            return self._states.consume(callback)
        except RuntimeError as exc:
            raise OAuthError(redact_secrets(str(exc))) from None

    def _exchange(self, code: str, client_id: str, secret: str, redirect_uri: str) -> str:
        short = ThreadsAPI.exchange_code(code, client_id, secret, redirect_uri)
        long = ThreadsAPI.exchange_long_lived(short["access_token"], secret)
        token = str(long.get("access_token") or short.get("access_token"))
        expires = expiration_from_payload(long) or expiration_from_payload(short)
        # TOKEN-2: connect_with_token owns the single expiry write
        # (Account.token_expires_at) and mirrors it to legacy settings.
        self.context.accounts.connect_with_token(token, expires_at=expires)
        return token

    def _exchange_manual_uri(self) -> None:
        if self._torn_down:
            return
        if self._worker is not None:
            QMessageBox.information(
                self,
                "Подождите",
                "Дождитесь завершения текущей попытки входа.",
            )
            return
        credentials = self._credentials()
        if not credentials:
            return
        raw = self.manual_uri.text().strip()
        if not raw:
            QMessageBox.warning(
                self, "Нет URL", "Вставьте полный URL, на который Meta перенаправила браузер."
            )
            return
        callback = parse_callback_url(raw)
        try:
            # State is consumed and the code is claimed only once: a replayed
            # URL cannot trigger a second token exchange.
            code = self._consume_callback(callback)
        except OAuthError as exc:
            QMessageBox.warning(self, "Проверка callback", str(exc))
            return
        client_id, secret = credentials
        # Reuse the exact redirect URI from the authorize step; editing the
        # field after generating the link must not change the exchange value.
        redirect_uri = self._pending_redirect_uri or self._redirect_uri()
        if not redirect_uri:
            return
        self.manual_uri.clear()
        self._start_worker(
            self._exchange,
            code,
            client_id,
            secret,
            redirect_uri,
            secret_values=(secret, code),
        )

    def _success(self, _token: str) -> None:
        if self._torn_down:
            return
        warning = self.context.accounts.last_secret_warning
        if warning:
            self.status.setText(warning)
            self.status.setObjectName("warning")
            QMessageBox.warning(self, "Токен сохранён только в памяти", warning)
        else:
            self.status.setText("Аккаунт подключён.")
            self.status.setObjectName("success")
        self.accept()

    def _error(self, message: str) -> None:
        if self._torn_down:
            return
        self._stop_server()
        message = self._redact(message)
        self.status.setText(message)
        self.status.setObjectName("danger")
        QMessageBox.warning(self, "Не удалось подключить Threads", message)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._teardown()
        super().closeEvent(event)

    def done(self, result: int) -> None:
        # accept()/reject() do not emit closeEvent, so cover both paths here.
        self._teardown()
        super().done(result)
