"""Settings: account, AI, parsing, publishing and local data."""

from __future__ import annotations

import logging

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSpinBox,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ...config import SecretStoreError
from ...integrations.threads_api import redact_secrets
from ...logging_setup import recent_logs
from ...utils import local_str
from ..dialogs import OAuthDialog
from ..widgets import BasePage, Card, PageHeader, SectionHeader

log = logging.getLogger("threads_trend_hunter.settings_ui")


def collection_notice(result, token: str = "") -> tuple[str, str]:
    """Build a safe UI message for a completed trend-collection cycle."""
    counts = f"Найдено {result.fetched}, новых {result.inserted}."
    errors = [redact_secrets(str(error), token) for error in (result.errors or [])]
    if not errors:
        return "success", counts
    first = errors[0]
    extra = f" Ещё ошибок: {len(errors) - 1}." if len(errors) > 1 else ""
    if result.fetched > 0:
        return "warning", f"{counts} Часть запросов не удалась: {first}{extra}"
    return "danger", f"Сбор трендов не удался. {first}{extra}"


class SettingsPage(BasePage):
    def __init__(self, context, signals, parent=None) -> None:
        super().__init__(context, signals, parent)
        root = QVBoxLayout(self)
        root.setContentsMargins(30, 26, 30, 30)
        root.setSpacing(14)
        header = PageHeader(
            "Settings",
            "Подключение, AI, частота сбора и безопасное хранение ключей.",
        )
        root.addWidget(header)
        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)
        self.tabs.addTab(self._account_tab(), "Аккаунт Threads")
        self.tabs.addTab(self._ai_tab(), "AI")
        self.tabs.addTab(self._collection_tab(), "Сбор трендов")
        self.tabs.addTab(self._publishing_tab(), "Публикации")
        self.tabs.addTab(self._data_tab(), "Данные и логи")

    # ---------------------------------------------------------------- account
    def _account_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        status_card = Card(accent=True)
        status_layout = QVBoxLayout(status_card)
        status_layout.setContentsMargins(18, 16, 18, 16)
        status_layout.setSpacing(7)
        status_layout.addWidget(SectionHeader("Состояние подключения"))
        self.connection_status = QLabel("Проверяю…")
        self.connection_status.setObjectName("h2")
        status_layout.addWidget(self.connection_status)
        self.connection_detail = QLabel("")
        self.connection_detail.setObjectName("muted")
        self.connection_detail.setWordWrap(True)
        status_layout.addWidget(self.connection_detail)
        layout.addWidget(status_card)

        mode_group = QGroupBox("Режим работы")
        mode_layout = QVBoxLayout(mode_group)
        self.demo_check = QCheckBox(
            "Демо-режим (синтетические данные, имитация публикаций)"
        )
        mode_layout.addWidget(self.demo_check)
        hint = QLabel(
            "Демо-режим позволяет пройти весь сценарий без ключей. Все демо-данные "
            "помечены в интерфейсе. Для реальной работы отключите его после подключения."
        )
        hint.setObjectName("small")
        hint.setWordWrap(True)
        mode_layout.addWidget(hint)
        mode_save = QPushButton("Применить режим")
        mode_save.setObjectName("secondary")
        mode_save.clicked.connect(self._save_mode)
        mode_layout.addWidget(mode_save, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(mode_group)

        token_group = QGroupBox("Access token")
        token_layout = QVBoxLayout(token_group)
        token_hint = QLabel(
            "Самый безопасный локальный вариант: создать долгоживущий токен в Meta "
            "Graph API Explorer и вставить его сюда. Токен сохраняется в системном "
            "хранилище ключей (keyring), а не в базе данных."
        )
        token_hint.setObjectName("muted")
        token_hint.setWordWrap(True)
        token_layout.addWidget(token_hint)
        self.token_edit = QLineEdit()
        self.token_edit.setEchoMode(QLineEdit.EchoMode.Password)
        self.token_edit.setPlaceholderText("Вставьте новый long-lived token (старый не показывается)")
        token_layout.addWidget(self.token_edit)
        token_actions = QHBoxLayout()
        save_token = QPushButton("Подключить токен")
        save_token.setObjectName("primary")
        save_token.clicked.connect(self._connect_token)
        token_actions.addWidget(save_token)
        oauth = QPushButton("Войти через Meta (OAuth)")
        oauth.clicked.connect(self._oauth)
        token_actions.addWidget(oauth)
        token_actions.addStretch()
        token_layout.addLayout(token_actions)
        layout.addWidget(token_group)

        actions_group = QGroupBox("Синхронизация")
        actions_layout = QVBoxLayout(actions_group)
        sync_row = QHBoxLayout()
        profile = QPushButton("Обновить профиль")
        profile.clicked.connect(self._sync_profile)
        sync_row.addWidget(profile)
        posts = QPushButton("Синхронизировать посты и статистику")
        posts.clicked.connect(self._sync_posts)
        sync_row.addWidget(posts)
        refresh_token = QPushButton("Обновить токен")
        refresh_token.clicked.connect(self._refresh_token)
        sync_row.addWidget(refresh_token)
        sync_row.addStretch()
        actions_layout.addLayout(sync_row)
        disconnect = QPushButton("Отключить аккаунт")
        disconnect.setObjectName("danger")
        disconnect.clicked.connect(self._disconnect)
        actions_layout.addWidget(disconnect, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(actions_group)

        limitations = QLabel(
            "Ограничение Meta: официальный keyword search возвращает текст, автора, "
            "ссылку и время, но не публичные лайки/ответы/репосты. Приложение не "
            "подделывает эти цифры и помечает такие посты. Метрики собственных "
            "публикаций доступны через Insights API при наличии "
            "threads_manage_insights."
        )
        limitations.setObjectName("small")
        limitations.setWordWrap(True)
        layout.addWidget(limitations)
        layout.addStretch()
        return page

    # --------------------------------------------------------------------- ai
    def _ai_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        group = QGroupBox("OpenAI / совместимый API")
        form = QFormLayout(group)
        self.openai_key = QLineEdit()
        self.openai_key.setEchoMode(QLineEdit.EchoMode.Password)
        self.openai_key.setPlaceholderText("Новый ключ (не отображается после сохранения)")
        form.addRow("API key:", self.openai_key)
        self.openai_model = QLineEdit()
        form.addRow("Модель:", self.openai_model)
        self.openai_base = QLineEdit()
        form.addRow("Base URL:", self.openai_base)
        self.style_notes = QTextEdit()
        self.style_notes.setMinimumHeight(90)
        form.addRow("Стиль:", self.style_notes)
        layout.addWidget(group)

        keyring_state = QLabel(
            "Системное хранилище ключей: "
            + ("доступно" if self.context.secrets.keyring_available else "недоступно")
        )
        keyring_state.setObjectName(
            "success" if self.context.secrets.keyring_available else "warning"
        )
        layout.addWidget(keyring_state)

        row = QHBoxLayout()
        save = QPushButton("Сохранить настройки AI")
        save.setObjectName("primary")
        save.clicked.connect(self._save_ai)
        row.addWidget(save)
        test = QPushButton("Проверить ключ")
        test.clicked.connect(self._test_ai)
        row.addWidget(test)
        analyze = QPushButton("Переанализировать аккаунт")
        analyze.clicked.connect(self._analyze)
        row.addWidget(analyze)
        row.addStretch()
        layout.addLayout(row)

        note = QLabel(
            "Без ключа приложение продолжает работать: анализ аккаунта и три варианта "
            "постов создаются локальной эвристикой. С ключом появляются AI-разбор "
            "трендов, индивидуальный стиль и более точная генерация."
        )
        note.setObjectName("muted")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        return page

    # ------------------------------------------------------------- collection
    def _collection_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        group = QGroupBox("Ключевые слова")
        group_layout = QVBoxLayout(group)
        hint = QLabel("Одно ключевое слово или фраза на строку. Не более 20 запросов за цикл.")
        hint.setObjectName("small")
        group_layout.addWidget(hint)
        self.keywords_edit = QTextEdit()
        self.keywords_edit.setMinimumHeight(140)
        group_layout.addWidget(self.keywords_edit)
        niche = QLabel("Слова ниши для оценки релевантности (через запятую):")
        niche.setObjectName("small")
        group_layout.addWidget(niche)
        self.niche_edit = QLineEdit()
        group_layout.addWidget(self.niche_edit)
        layout.addWidget(group)

        params = QGroupBox("Параметры сбора")
        form = QFormLayout(params)
        self.period_days = QSpinBox()
        self.period_days.setRange(1, 30)
        self.period_days.setSuffix(" дн.")
        form.addRow("Окно поиска:", self.period_days)
        self.search_type = QComboBox()
        self.search_type.addItem("TOP — популярные", "TOP")
        self.search_type.addItem("RECENT — свежие", "RECENT")
        form.addRow("Тип поиска:", self.search_type)
        self.collect_limit = QSpinBox()
        self.collect_limit.setRange(1, 100)
        form.addRow("Лимит на запрос:", self.collect_limit)
        self.parser_interval = QSpinBox()
        self.parser_interval.setRange(10, 1440)
        self.parser_interval.setSuffix(" мин")
        form.addRow("Интервал сбора:", self.parser_interval)
        self.parser_enabled = QCheckBox("Автоматический сбор по расписанию")
        form.addRow("", self.parser_enabled)
        layout.addWidget(params)

        suggestions = QGroupBox("Автоподбор поисковых запросов")
        suggestions_layout = QVBoxLayout(suggestions)
        suggestions_hint = QLabel(
            "Запросы формируются по темам и содержанию публикаций, интересам "
            "аудитории, смежным тематикам и лексике аккаунта. Текущие поисковые "
            "запросы не изменятся, пока вы не выберете нужные и не нажмёте "
            "«Применить выбранные» с подтверждением."
        )
        suggestions_hint.setObjectName("small")
        suggestions_hint.setWordWrap(True)
        suggestions_layout.addWidget(suggestions_hint)
        suggest_row = QHBoxLayout()
        self.suggest_button = QPushButton("Предложить запросы")
        self.suggest_button.setObjectName("secondary")
        self.suggest_button.clicked.connect(self._suggest_queries)
        suggest_row.addWidget(self.suggest_button)
        suggest_row.addStretch()
        suggestions_layout.addLayout(suggest_row)
        self.suggestion_status = QLabel(
            "Текущие запросы не изменяются до подтверждения."
        )
        self.suggestion_status.setObjectName("small")
        self.suggestion_status.setWordWrap(True)
        suggestions_layout.addWidget(self.suggestion_status)
        self.query_suggestions = QListWidget()
        self.query_suggestions.setMinimumHeight(140)
        self.query_suggestions.setSelectionMode(
            QAbstractItemView.SelectionMode.ExtendedSelection
        )
        self.query_suggestions.itemChanged.connect(self._update_suggestion_buttons)
        self.query_suggestions.itemSelectionChanged.connect(
            self._update_suggestion_buttons
        )
        self.query_suggestions.itemDoubleClicked.connect(
            lambda _item: self._edit_suggestion()
        )
        suggestions_layout.addWidget(self.query_suggestions)
        suggestion_actions = QHBoxLayout()
        self.edit_suggestion_button = QPushButton("Редактировать")
        self.edit_suggestion_button.setObjectName("secondary")
        self.edit_suggestion_button.clicked.connect(self._edit_suggestion)
        suggestion_actions.addWidget(self.edit_suggestion_button)
        self.delete_suggestions_button = QPushButton("Удалить выбранное")
        self.delete_suggestions_button.setObjectName("ghost")
        self.delete_suggestions_button.clicked.connect(self._delete_suggestions)
        suggestion_actions.addWidget(self.delete_suggestions_button)
        self.apply_suggestions_button = QPushButton("Применить выбранные")
        self.apply_suggestions_button.setObjectName("primary")
        self.apply_suggestions_button.clicked.connect(self._apply_suggestions)
        suggestion_actions.addWidget(self.apply_suggestions_button)
        suggestion_actions.addStretch()
        suggestions_layout.addLayout(suggestion_actions)
        self._update_suggestion_buttons()
        layout.addWidget(suggestions)

        row = QHBoxLayout()
        save = QPushButton("Сохранить настройки")
        save.setObjectName("primary")
        save.clicked.connect(self._save_collection)
        row.addWidget(save)
        collect = QPushButton("Собрать сейчас")
        collect.clicked.connect(self._collect)
        row.addWidget(collect)
        row.addStretch()
        layout.addLayout(row)
        note = QLabel(
            "Лимит официального API — 2 200 keyword-запросов на пользователя за 24 часа. "
            "Приложение не использует сторонние скраперы и обход ограничений."
        )
        note.setObjectName("small")
        note.setWordWrap(True)
        layout.addWidget(note)
        layout.addStretch()
        return page

    # -------------------------------------------------------------- publishing
    def _publishing_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        group = QGroupBox("Безопасность публикаций")
        group_layout = QVBoxLayout(group)
        self.manual_check = QCheckBox(
            "Требовать ручное подтверждение в момент публикации (рекомендуется)"
        )
        group_layout.addWidget(self.manual_check)
        self.auto_check = QCheckBox(
            "Разрешить автоматическую публикацию по расписанию без подтверждения"
        )
        group_layout.addWidget(self.auto_check)
        warning = QLabel(
            "Включайте автопубликацию только после проверки стиля и токена. Даже в "
            "автоматическом режиме приложение отправляет посты только через "
            "официальный Threads API."
        )
        warning.setObjectName("warning")
        warning.setWordWrap(True)
        group_layout.addWidget(warning)
        self.demo_publish_check = QCheckBox(
            "Разрешить имитацию публикации в демо-режиме"
        )
        group_layout.addWidget(self.demo_publish_check)
        layout.addWidget(group)
        save = QPushButton("Сохранить настройки публикации")
        save.setObjectName("primary")
        save.clicked.connect(self._save_publishing)
        layout.addWidget(save, alignment=Qt.AlignmentFlag.AlignLeft)
        limits = QLabel(
            "Официальный лимит Threads — 250 публикаций и 1000 ответов за 24 часа "
            "на пользователя. Приложение показывает ошибки API и не пытается их обойти."
        )
        limits.setObjectName("small")
        limits.setWordWrap(True)
        layout.addWidget(limits)
        layout.addStretch()
        return page

    # -------------------------------------------------------------------- data
    def _data_tab(self) -> QWidget:
        page, layout = self._scroll_tab()
        paths = QGroupBox("Локальные файлы")
        form = QFormLayout(paths)
        form.addRow("База данных:", QLabel(str(self.context.config.db_path)))
        form.addRow("Резервные копии:", QLabel(str(self.context.config.backup_dir)))
        form.addRow("Логи:", QLabel(str(self.context.config.log_file)))
        layout.addWidget(paths)

        backup_group = QGroupBox("Резервное копирование")
        backup_layout = QVBoxLayout(backup_group)
        row = QHBoxLayout()
        make = QPushButton("Создать резервную копию")
        make.setObjectName("primary")
        make.clicked.connect(self._backup)
        row.addWidget(make)
        open_dir = QPushButton("Открыть папку данных")
        open_dir.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.context.config.data_dir)))
        )
        row.addWidget(open_dir)
        row.addStretch()
        backup_layout.addLayout(row)
        self.backup_list = QListWidget()
        self.backup_list.setMaximumHeight(140)
        backup_layout.addWidget(self.backup_list)
        restore = QPushButton("Восстановить выбранную копию и закрыть приложение")
        restore.setObjectName("danger")
        restore.clicked.connect(self._restore)
        backup_layout.addWidget(restore, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(backup_group)

        logs_group = QGroupBox("Последние записи лога")
        logs_layout = QVBoxLayout(logs_group)
        self.logs_view = QTextEdit()
        self.logs_view.setReadOnly(True)
        self.logs_view.setMinimumHeight(180)
        self.logs_view.setStyleSheet("font-family:monospace;font-size:11px;")
        logs_layout.addWidget(self.logs_view)
        refresh = QPushButton("Обновить лог")
        refresh.setObjectName("ghost")
        refresh.clicked.connect(self._refresh_logs)
        logs_layout.addWidget(refresh, alignment=Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(logs_group)
        layout.addStretch()
        return page

    # ------------------------------------------------------------------ helpers
    def _scroll_tab(self) -> tuple[QWidget, QVBoxLayout]:
        from PySide6.QtWidgets import QScrollArea

        page = QWidget()
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        content = QWidget()
        scroll.setWidget(content)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(4, 16, 16, 20)
        layout.setSpacing(14)
        return page, layout

    def refresh(self) -> None:
        s = self.context.settings
        account = self.context.accounts.active_account()
        demo = s.get_bool("demo_mode", True)
        token_source = self.context.secrets.source("threads_access_token")
        token_label = {
            "memory": "только в памяти",
            "keyring": "сохранён",
            "env": "из ENV THREADS_ACCESS_TOKEN",
        }.get(token_source, "нет")
        if account:
            mode = "ДЕМО" if demo else "THREADS API"
            self.connection_status.setText(f"{account.display_handle} · {mode}")
            details = (
                f"{account.name or 'Без имени'} · подписчиков: "
                f"{account.followers_count if account.followers_count is not None else '—'} · "
                f"токен: {token_label}"
            )
            expiry = self.context.accounts.token_expiry(account)
            if not demo and expiry:
                if self.context.accounts.token_is_expired(account=account):
                    details += " · срок истёк, обновите токен"
                else:
                    details += f" · до {local_str(expiry, '%d.%m.%Y %H:%M')}"
            if token_source != "env" and self.context.secrets.env_is_shadowed(
                "threads_access_token"
            ):
                details += " · ENV-токен игнорируется: используется сохранённый"
            if self.context.accounts.last_secret_warning:
                details += " · токен только в памяти"
            self.connection_detail.setText(details)
        else:
            if token_source == "env":
                self.connection_status.setText("Аккаунт не подключён · ENV-токен")
                self.connection_detail.setText(
                    "Обнаружен THREADS_ACCESS_TOKEN из окружения. Он будет "
                    "использован как внешний токен; подключите аккаунт, чтобы "
                    "привязать его к профилю и сроку действия."
                )
            else:
                self.connection_status.setText("Аккаунт не подключён")
                self.connection_detail.setText(
                    "Включён демо-режим или ожидается токен."
                )
        self.demo_check.setChecked(demo)
        self.openai_key.clear()
        self.openai_model.setText(str(s.get("openai_model", "gpt-4o-mini")))
        self.openai_base.setText(str(s.get("openai_base_url", "https://api.openai.com/v1")))
        self.style_notes.setPlainText(str(s.get("style_notes", "")))
        self.keywords_edit.setPlainText("\n".join(s.get_list("keywords")))
        self.niche_edit.setText(", ".join(s.get_list("niche_keywords")))
        self.period_days.setValue(s.get_int("collect_period_days", 7))
        index = self.search_type.findData(s.get("collect_search_type", "TOP"))
        self.search_type.setCurrentIndex(max(0, index))
        self.collect_limit.setValue(s.get_int("collect_limit", 50))
        self.parser_interval.setValue(s.get_int("parser_interval_minutes", 60))
        self.parser_enabled.setChecked(s.get_bool("parser_enabled", True))
        self.manual_check.setChecked(s.get_bool("require_manual_approval", True))
        self.auto_check.setChecked(s.get_bool("auto_publish_enabled", False))
        self.demo_publish_check.setChecked(s.get_bool("allow_demo_publish", True))
        self._refresh_backups()
        self._refresh_logs()

    def _save_mode(self) -> None:
        demo = self.demo_check.isChecked()
        if not demo and not self.context.secrets.has("threads_access_token"):
            QMessageBox.warning(
                self,
                "Нужен токен",
                "Сначала подключите Threads API. Без токена можно работать только в демо-режиме.",
            )
            self.demo_check.setChecked(True)
            return
        current_demo = self.context.settings.get_bool("demo_mode", True)
        if demo != current_demo:
            counts = self.context.publishing.counts()
            pending = sum(
                counts.get(status, 0)
                for status in ("scheduled", "awaiting_approval", "publishing")
            )
            if pending:
                answer = QMessageBox.question(
                    self,
                    "В очереди есть публикации",
                    f"В очереди {pending} публикаций. После смены режима они не будут "
                    "отправлены автоматически: перенесите их заново, чтобы применить "
                    "новый режим. Продолжить?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                )
                if answer != QMessageBox.StandardButton.Yes:
                    self.demo_check.setChecked(current_demo)
                    return
        self.context.settings.set("demo_mode", demo)
        self.notify("Режим обновлён.", "success")
        self.refresh()
        self.signals.data_changed.emit()

    def _connect_token(self) -> None:
        token = self.token_edit.text().strip()
        if not token:
            QMessageBox.information(self, "Токен не введён", "Вставьте access token Threads.")
            return
        self.notify("Проверяю токен и подключаю аккаунт…")

        def done(account) -> None:
            self.token_edit.clear()
            self.notify(f"Подключено: @{account.username}", "success")
            warning = self.context.accounts.last_secret_warning
            if warning:
                self.show_error(warning, "Токен сохранён только в памяти")
            self.refresh()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.show_error(message, "Подключение Threads")

        self.run_task(
            lambda: self.context.accounts.connect_with_token(token),
            done,
            on_error=failed,
        )

    def _oauth(self) -> None:
        dialog = OAuthDialog(self.context, self)
        if dialog.exec() == OAuthDialog.DialogCode.Accepted:
            self.notify("Аккаунт подключён через Meta OAuth.", "success")
            self.refresh()
            self.signals.data_changed.emit()

    def _sync_profile(self) -> None:
        self.notify("Обновляю профиль…")
        self.run_task(
            lambda: self.context.accounts.sync_profile(),
            lambda _account: (self.notify("Профиль обновлён.", "success"), self.refresh()),
            on_error=lambda message: self.show_error(
                message, "Синхронизация профиля не выполнена"
            ),
        )

    def _sync_posts(self) -> None:
        self.notify("Синхронизирую посты и Insights…")
        self.run_task(
            lambda: self.context.accounts.sync_own_posts(),
            lambda result: (
                self.notify(
                    f"Синхронизация: {result['fetched']} постов, "
                    f"{result['inserted']} новых.",
                    "success",
                ),
                self.refresh(),
                self.signals.data_changed.emit(),
            ),
            on_error=lambda message: self.show_error(
                message, "Синхронизация публикаций не выполнена"
            ),
        )

    def _refresh_token(self) -> None:
        def done(_payload) -> None:
            warning = self.context.accounts.last_secret_warning
            if warning:
                self.show_error(warning, "Токен сохранён только в памяти")
            else:
                self.notify("Токен обновлён.", "success")
            self.refresh()

        self.run_task(
            lambda: self.context.accounts.refresh_token(force=True),
            done,
            on_error=lambda message: self.show_error(message, "Обновление токена"),
        )

    def _disconnect(self) -> None:
        if (
            QMessageBox.question(
                self,
                "Отключить аккаунт",
                "Удалить токен из системного хранилища и перейти в демо-режим?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        self.context.accounts.disconnect()
        self.notify("Аккаунт отключён.", "success")
        self.refresh()
        self.signals.data_changed.emit()

    def _save_ai(self) -> None:
        values = {
            "openai_model": self.openai_model.text().strip() or "gpt-4o-mini",
            "openai_base_url": self.openai_base.text().strip()
            or "https://api.openai.com/v1",
            "style_notes": self.style_notes.toPlainText().strip(),
        }
        key = self.openai_key.text().strip()
        warning = ""
        if key:
            try:
                self.context.secrets.set("openai_api_key", key)
            except SecretStoreError as exc:
                warning = str(exc)
            self.context.ai.reset_client()
        self.context.settings.set_many(values)
        self.openai_key.clear()
        self.notify(warning or "Настройки AI сохранены.", "warning" if warning else "success")
        self.signals.data_changed.emit()

    def _test_ai(self) -> None:
        if not self.context.ai.configured:
            QMessageBox.warning(self, "Нет ключа", "Сначала сохраните OpenAI API key.")
            return
        self.notify("Проверяю OpenAI API…")
        self.run_task(
            self.context.ai.test_connection,
            lambda result: self.notify(f"API отвечает: {result}", "success"),
            on_error=lambda message: self.show_error(message, "OpenAI"),
        )

    def _analyze(self) -> None:
        self.notify("Анализирую аккаунт…")
        self.run_task(
            lambda: self.context.accounts.analyze_account(self.context.ai),
            lambda _result: (
                self.notify("Анализ аккаунта обновлён.", "success"),
                self.signals.data_changed.emit(),
            ),
            on_error=lambda message: self.show_error(message, "AI-анализ"),
        )

    def _save_collection(self) -> None:
        keywords = [
            line.strip()
            for line in self.keywords_edit.toPlainText().splitlines()
            if line.strip()
        ][:20]
        if not keywords:
            QMessageBox.warning(self, "Нет ключевых слов", "Добавьте хотя бы одно слово.")
            return
        niche = [part.strip() for part in self.niche_edit.text().split(",") if part.strip()]
        self.context.settings.set_many(
            {
                "keywords": keywords,
                "niche_keywords": niche,
                "collect_period_days": self.period_days.value(),
                "collect_search_type": self.search_type.currentData(),
                "collect_limit": self.collect_limit.value(),
                "parser_interval_minutes": self.parser_interval.value(),
                "parser_enabled": self.parser_enabled.isChecked(),
            }
        )
        self.context.scheduler.reschedule_parser(self.parser_interval.value())
        self.notify("Настройки сбора сохранены.", "success")

    def _suggest_queries(self) -> None:
        self.notify("Подбираю поисковые запросы…")
        self.suggest_button.setEnabled(False)

        def done(result) -> None:
            self.suggest_button.setEnabled(True)
            self._on_suggestions(result)

        def failed(message: str) -> None:
            self.suggest_button.setEnabled(True)
            self.show_error(message, "Подбор поисковых запросов")

        self.run_task(
            lambda: self.context.accounts.suggest_search_queries(self.context.ai),
            done,
            on_error=failed,
        )

    def _on_suggestions(self, result) -> None:
        queries = [
            " ".join(str(query or "").split()).strip()[:120]
            for query in (result.get("queries", []) if isinstance(result, dict) else [])
        ]
        queries = [query for query in queries if query]
        source = result.get("source", "heuristic") if isinstance(result, dict) else "heuristic"
        language = result.get("language", "ru") if isinstance(result, dict) else "ru"
        error = result.get("_error") if isinstance(result, dict) else None
        source_label = "AI" if source == "ai" else "локальный подбор"
        language_label = "русский" if language == "ru" else "English"
        self.query_suggestions.blockSignals(True)
        self.query_suggestions.clear()
        for query in queries:
            item = QListWidgetItem(query)
            item.setFlags(
                item.flags()
                | Qt.ItemFlag.ItemIsUserCheckable
                | Qt.ItemFlag.ItemIsEditable
            )
            item.setCheckState(Qt.CheckState.Checked)
            self.query_suggestions.addItem(item)
        self.query_suggestions.blockSignals(False)
        status = (
            f"Предложено запросов: {len(queries)} · источник: {source_label} · "
            f"язык: {language_label}. Текущие запросы не изменены."
        )
        if error:
            status += " AI недоступен, использован локальный подбор."
        self.suggestion_status.setText(status)
        self._update_suggestion_buttons()

    def _edit_suggestion(self) -> None:
        item = self.query_suggestions.currentItem()
        if item is None:
            selected = self.query_suggestions.selectedItems()
            item = selected[0] if selected else None
        if item is None:
            return
        text, accepted = QInputDialog.getText(
            self,
            "Редактировать запрос",
            "Поисковый запрос:",
            text=item.text(),
        )
        if not accepted:
            return
        updated = " ".join(str(text or "").split()).strip()[:120]
        if not updated:
            return
        item.setText(updated)
        self._update_suggestion_buttons()

    def _delete_suggestions(self) -> None:
        selected = self.query_suggestions.selectedItems()
        if not selected:
            return
        for item in selected:
            row = self.query_suggestions.row(item)
            if row >= 0:
                self.query_suggestions.takeItem(row)
        self._update_suggestion_buttons()

    def _apply_suggestions(self) -> None:
        selected: list[str] = []
        for index in range(self.query_suggestions.count()):
            item = self.query_suggestions.item(index)
            if item.checkState() == Qt.CheckState.Checked:
                text = " ".join(item.text().split()).strip()[:120]
                if text:
                    selected.append(text)
        if not selected:
            QMessageBox.information(
                self,
                "Нет выбранных запросов",
                "Отметьте хотя бы один запрос для применения.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Применить поисковые запросы?",
            f"Заменить текущие поисковые запросы выбранными ({len(selected)})? "
            "Изменение вступит в силу только после подтверждения.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            QMessageBox.StandardButton.Cancel,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        try:
            saved = self.context.trends.set_keywords(selected)
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Применение поисковых запросов")
            return
        self.keywords_edit.setPlainText("\n".join(saved))
        self.suggestion_status.setText(
            f"Применено поисковых запросов: {len(saved)}. Список предложений сохранён."
        )
        self.notify(f"Применено поисковых запросов: {len(saved)}.", "success")
        self.signals.data_changed.emit()

    def _update_suggestion_buttons(self) -> None:
        if not hasattr(self, "edit_suggestion_button"):
            return
        has_selection = bool(self.query_suggestions.selectedItems())
        self.edit_suggestion_button.setEnabled(has_selection)
        self.delete_suggestions_button.setEnabled(has_selection)
        checked = any(
            self.query_suggestions.item(index).checkState() == Qt.CheckState.Checked
            for index in range(self.query_suggestions.count())
        )
        self.apply_suggestions_button.setEnabled(checked)

    def _collect(self) -> None:
        self.notify("Запускаю сбор…")
        self.run_task(
            self.context.trends.collect,
            self._on_collected,
            on_error=lambda message: self.show_error(message, "Сбор трендов"),
        )

    def _on_collected(self, result) -> None:
        token = self.context.secrets.get("threads_access_token") or ""
        tone, message = collection_notice(result, token)
        if tone == "danger":
            self.show_error(message, "Сбор трендов")
        else:
            self.notify(message, tone)
        self.signals.data_changed.emit()

    def _save_publishing(self) -> None:
        if self.auto_check.isChecked():
            if (
                QMessageBox.question(
                    self,
                    "Включить автопубликацию?",
                    "Посты будут отправляться без ручного подтверждения. "
                    "Продолжить?",
                    QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                )
                != QMessageBox.StandardButton.Yes
            ):
                self.auto_check.setChecked(False)
                return
        self.context.settings.set_many(
            {
                "require_manual_approval": self.manual_check.isChecked(),
                "auto_publish_enabled": self.auto_check.isChecked(),
                "allow_demo_publish": self.demo_publish_check.isChecked(),
            }
        )
        self.notify("Настройки публикаций сохранены.", "success")

    # ------------------------------------------------------------------- data
    def _refresh_backups(self) -> None:
        self.backup_list.clear()
        for item in self.context.backup.list():
            self.backup_list.addItem(
                f"{item['name']} · {item['size'] / 1024:.0f} КБ · "
                f"{item['created_at'].strftime('%d.%m.%Y %H:%M')}"
            )

    def _backup(self) -> None:
        try:
            path = self.context.backup.create()
            self._refresh_backups()
            self.notify(f"Резервная копия: {path.name}", "success")
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Резервное копирование")

    def _restore(self) -> None:
        index = self.backup_list.currentRow()
        backups = self.context.backup.list()
        if index < 0 or index >= len(backups):
            QMessageBox.information(self, "Не выбрано", "Выберите резервную копию.")
            return
        if (
            QMessageBox.warning(
                self,
                "Восстановление базы",
                "Текущая база будет заменена. Перед заменой создаётся страховочная копия. "
                "Приложение закроется. Продолжить?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
            )
            != QMessageBox.StandardButton.Yes
        ):
            return
        try:
            self.context.backup.restore(backups[index]["path"])
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Восстановление")
            return
        QMessageBox.information(
            self,
            "Готово",
            "База восстановлена. Приложение будет закрыто — запустите его снова.",
        )
        from PySide6.QtWidgets import QApplication

        try:
            self.context.scheduler.shutdown()
        finally:
            QApplication.quit()

    def _refresh_logs(self) -> None:
        self.logs_view.setPlainText("\n".join(recent_logs(180)))
