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
    DEFAULT_SCOPES,
    LocalOAuthServer,
    parse_callback_url,
    validate_state,
)
from ..integrations.threads_api import ThreadsAPI, expiration_from_payload
from ..utils import as_utc, local_str, utcnow
from .widgets import Badge, Worker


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

        form = QFormLayout()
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
        layout.addLayout(form)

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
        self._expected_state = ""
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

        form = QFormLayout()
        form.setSpacing(10)
        self.client_id = QLineEdit()
        self.client_id.setPlaceholderText("Threads App ID")
        self.client_id.setText(str(context.secrets.get("threads_app_id") or ""))
        self.client_secret = QLineEdit()
        self.client_secret.setEchoMode(QLineEdit.EchoMode.Password)
        self.client_secret.setPlaceholderText("App Secret — не сохраняется")
        self.redirect_uri = QLineEdit("http://127.0.0.1:8765/callback")
        form.addRow("Threads App ID:", self.client_id)
        form.addRow("App Secret:", self.client_secret)
        form.addRow("Redirect URI:", self.redirect_uri)
        layout.addLayout(form)

        scopes = QLabel("Запрашиваемые права: " + ", ".join(DEFAULT_SCOPES))
        scopes.setObjectName("small")
        scopes.setWordWrap(True)
        layout.addWidget(scopes)

        row = QHBoxLayout()
        self.start_button = QPushButton("Открыть окно Meta")
        self.start_button.setObjectName("primary")
        self.start_button.clicked.connect(self._start_browser)
        row.addWidget(self.start_button)
        self.manual_button = QPushButton("Обменять код вручную…")
        self.manual_button.clicked.connect(self._manual_exchange)
        row.addWidget(self.manual_button)
        row.addStretch()
        layout.addLayout(row)

        self.status = QLabel("Ожидание.")
        self.status.setObjectName("muted")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)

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

    # ------------------------------------------------------------------ oauth
    def _credentials(self) -> tuple[str, str] | None:
        client_id = self.client_id.text().strip()
        secret = self.client_secret.text().strip()
        if not client_id or not secret:
            QMessageBox.warning(self, "Нужны данные", "Введите Threads App ID и App Secret.")
            return None
        scopes = DEFAULT_SCOPES
        try:
            self.context.secrets.set("threads_app_id", client_id)
        except Exception:
            pass
        return client_id, secret

    def _start_browser(self) -> None:
        credentials = self._credentials()
        if not credentials:
            return
        client_id, _secret = credentials
        redirect_uri = self.redirect_uri.text().strip()
        if redirect_uri.rstrip("/") != "http://127.0.0.1:8765/callback":
            QMessageBox.warning(
                self,
                "Нестандартный redirect URI",
                "Встроенный локальный сервер умеет принимать только "
                "http://127.0.0.1:8765/callback. Для другого URI используйте "
                "обмен кода вручную.",
            )
            return
        self._server = LocalOAuthServer()
        try:
            self._server.start()
        except OSError as exc:
            QMessageBox.warning(
                self,
                "Порт занят",
                f"Не удалось запустить локальный обработчик: {exc}. "
                "Закройте приложение, использующее порт 8765, или обменяйте код вручную.",
            )
            return
        self._expected_state = self._server.state
        url = self._server.authorize_url(client_id)
        self.status.setText("Браузер открыт. Завершите вход в Threads и разрешите доступ.")
        self.start_button.setEnabled(False)
        QDesktopServices.openUrl(QUrl(url))
        self._worker = Worker(self._wait_and_exchange, client_id, _secret, redirect_uri)
        self._worker.signals.result.connect(self._success)
        self._worker.signals.error.connect(self._error)
        self._worker.signals.done.connect(self._cleanup_server)
        QThreadPool.globalInstance().start(self._worker)

    def _wait_and_exchange(self, client_id: str, secret: str, redirect_uri: str) -> str:
        assert self._server is not None
        callback = self._server.wait(timeout=180)
        if callback.error:
            raise RuntimeError(callback.error_description or callback.error)
        validate_state(callback, self._expected_state)
        if not callback.code:
            raise RuntimeError("Meta не вернула код авторизации.")
        return self._exchange(callback.code, client_id, secret, redirect_uri)

    def _exchange(self, code: str, client_id: str, secret: str, redirect_uri: str) -> str:
        short = ThreadsAPI.exchange_code(code, client_id, secret, redirect_uri)
        long = ThreadsAPI.exchange_long_lived(short["access_token"], secret)
        token = str(long.get("access_token") or short.get("access_token"))
        expires = expiration_from_payload(long)
        self.context.accounts.connect_with_token(token)
        if expires:
            self.context.settings.set("threads_token_expires_at", expires.isoformat())
        return token

    def _exchange_manual_uri(self) -> None:
        credentials = self._credentials()
        if not credentials:
            return
        callback = parse_callback_url(self.manual_uri.text().strip())
        if not callback.code:
            QMessageBox.warning(
                self, "Нет кода", "Вставьте полный URL, на который Meta перенаправила браузер."
            )
            return
        if not self._expected_state:
            QMessageBox.warning(
                self,
                "Нет state",
                "Сначала нажмите «Открыть окно Meta», чтобы приложение создало "
                "защитный state, затем вставьте URL перенаправления.",
            )
            return
        try:
            validate_state(callback, self._expected_state)
        except RuntimeError as exc:
            QMessageBox.warning(self, "Проверка state", str(exc))
            return
        client_id, secret = credentials
        redirect_uri = self.redirect_uri.text().strip()
        self.manual_exchange_button.setEnabled(False)
        self._worker = Worker(self._exchange, callback.code, client_id, secret, redirect_uri)
        self._worker.signals.result.connect(self._success)
        self._worker.signals.error.connect(self._error)
        self._worker.signals.done.connect(
            lambda: self.manual_exchange_button.setEnabled(True)
        )
        QThreadPool.globalInstance().start(self._worker)

    def _manual_exchange(self) -> None:
        self.manual_uri.setFocus()
        self.status.setText(
            "Откройте окно Meta, войдите и скопируйте URL, на который вас перенаправит браузер."
        )

    def _success(self, _token: str) -> None:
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
        self.start_button.setEnabled(True)
        self.status.setText(message)
        self.status.setObjectName("danger")
        QMessageBox.warning(self, "Не удалось подключить Threads", message)

    def _cleanup_server(self) -> None:
        if self._server:
            self._server.stop()
            self._server = None

    def closeEvent(self, event) -> None:  # noqa: N802
        self._cleanup_server()
        super().closeEvent(event)
