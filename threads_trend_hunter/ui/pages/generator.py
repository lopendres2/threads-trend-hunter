"""AI Generator page: three original variants per trend, editing and hand-off."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from ...services.generation import VARIANT_STATUS_LABELS
from ...services.scoring import TOPIC_LABELS
from ...utils import format_count, local_str
from ..dialogs import ScheduleDialog, confirm_publish
from ..widgets import Badge, BasePage, Card, EmptyState, PageHeader, clear_layout

GENERATOR_PERIOD_HOURS = 24 * 7
GENERATOR_MIN_RELEVANCE = 35.0
DEFAULT_SOURCE_TEXT = "Сначала соберите тренды в Trend Hunter."
GENERATOR_EMPTY_TEXT = (
    f"Нет подходящих трендов: нужен пост не старше "
    f"{GENERATOR_PERIOD_HOURS // 24} дней с релевантностью не ниже "
    f"{GENERATOR_MIN_RELEVANCE:.0f}. Соберите тренды заново или откройте Trend Hunter."
)


class GeneratorPage(BasePage):
    def __init__(self, context, signals, parent=None) -> None:
        super().__init__(context, signals, parent)
        self.current_trend_id: int | None = None
        self._empty_source_text = DEFAULT_SOURCE_TEXT
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        root.addWidget(scroll)
        body = QWidget()
        scroll.setWidget(body)
        self.body_layout = QVBoxLayout(body)
        self.body_layout.setContentsMargins(30, 26, 30, 34)
        self.body_layout.setSpacing(16)

        self.header = PageHeader(
            "AI Generator",
            "Три разных угла на основе успешной механики — без копирования чужого текста.",
        )
        self.generate_button = QPushButton("Сгенерировать 3 варианта")
        self.generate_button.setObjectName("primary")
        self.generate_button.clicked.connect(self._generate)
        self.header.add_action(self.generate_button)
        self.body_layout.addWidget(self.header)

        source = Card()
        source_layout = QVBoxLayout(source)
        source_layout.setContentsMargins(18, 16, 18, 16)
        source_layout.setSpacing(9)
        top = QHBoxLayout()
        label = QLabel("Идея-источник")
        label.setObjectName("h2")
        top.addWidget(label)
        top.addSpacing(12)
        self.trend_combo = QComboBox()
        self.trend_combo.setMinimumWidth(380)
        self.trend_combo.currentIndexChanged.connect(self._on_trend_changed)
        top.addWidget(self.trend_combo, 1)
        self.topic_badge = Badge("—")
        top.addWidget(self.topic_badge)
        source_layout.addLayout(top)
        self.original_text = QLabel("Выберите тренд, чтобы увидеть оригинал.")
        self.original_text.setWordWrap(True)
        self.original_text.setStyleSheet(
            "background:#12100f;border:1px solid #2d2823;border-radius:10px;"
            "padding:12px;color:#d8d0c6;font-size:13px;line-height:1.4;"
        )
        source_layout.addWidget(self.original_text)
        self.original_meta = QLabel()
        self.original_meta.setObjectName("small")
        source_layout.addWidget(self.original_meta)
        self.ai_note = QLabel()
        self.ai_note.setWordWrap(True)
        self.ai_note.setObjectName("muted")
        source_layout.addWidget(self.ai_note)
        self.account_hint = QLabel()
        self.account_hint.setObjectName("small")
        self.account_hint.setWordWrap(True)
        source_layout.addWidget(self.account_hint)
        self.body_layout.addWidget(source)

        self.ai_banner = QFrame()
        self.ai_banner.setObjectName("demoBanner")
        banner_layout = QHBoxLayout(self.ai_banner)
        banner_layout.setContentsMargins(14, 10, 14, 10)
        banner_layout.addWidget(Badge("ЛОКАЛЬНО", "gold"))
        banner_text = QLabel(
            "OpenAI API не настроен. Приложение создаст три аккуратных варианта "
            "по локальным шаблонам; для глубокой генерации добавьте ключ в настройках."
        )
        banner_text.setObjectName("muted")
        banner_text.setWordWrap(True)
        banner_layout.addWidget(banner_text, 1)
        self.body_layout.addWidget(self.ai_banner)

        self.variants_layout = QVBoxLayout()
        self.variants_layout.setSpacing(13)
        self.body_layout.addLayout(self.variants_layout)
        self.body_layout.addStretch()

    # ------------------------------------------------------------------ data
    def set_trend(self, trend_id: int) -> None:
        self.current_trend_id = trend_id
        self._load_trends(select_id=trend_id)
        self._load_trend(self.current_trend_id)
        self._load_variants()

    def refresh(self) -> None:
        self.ai_banner.setVisible(not self.context.ai.configured)
        account = self.context.accounts.active_account()
        analysis = (
            self.context.accounts.latest_analysis(account.id) if account else None
        )
        if analysis:
            self.account_hint.setText(
                f"Стиль аккаунта: {analysis.tone or 'не определён'} · "
                f"аудитория: {(analysis.audience or '—')[:180]}"
            )
        else:
            self.account_hint.setText(
                "Стиль аккаунта ещё не проанализирован. Запустите AI-анализ на Dashboard."
            )
        self._load_trends(select_id=self.current_trend_id)
        if self.current_trend_id is None and self.trend_combo.count():
            self.current_trend_id = self.trend_combo.currentData()
        self._load_trend(self.current_trend_id)
        self._load_variants()

    def _load_trends(self, select_id: int | None = None) -> None:
        trends = self.context.trends.list_trends(
            limit=60,
            period_hours=GENERATOR_PERIOD_HOURS,
            min_relevance=GENERATOR_MIN_RELEVANCE,
            include_demo=self.context.settings.get_bool("demo_mode", True),
        )
        current = select_id or self.trend_combo.currentData()
        self.trend_combo.blockSignals(True)
        self.trend_combo.clear()
        for trend in trends:
            text = " ".join((trend.text or "").split())
            prefix = "ДЕМО · " if trend.is_demo else ""
            self.trend_combo.addItem(
                f"{prefix}{trend.trend_score:.0f} · {TOPIC_LABELS.get(trend.topic, trend.topic)} · {text[:70]}",
                trend.id,
            )
        index = self.trend_combo.findData(current)
        if index < 0 and trends:
            index = 0
        if index >= 0:
            self.trend_combo.setCurrentIndex(index)
            self.current_trend_id = self.trend_combo.itemData(index)
        else:
            self.current_trend_id = None
        self._empty_source_text = DEFAULT_SOURCE_TEXT if trends else GENERATOR_EMPTY_TEXT
        self.trend_combo.blockSignals(False)

    def _on_trend_changed(self, _index: int) -> None:
        trend_id = self.trend_combo.currentData()
        if trend_id is None:
            return
        self.current_trend_id = int(trend_id)
        self._load_trend(self.current_trend_id)
        self._load_variants()

    def _load_trend(self, trend_id: int | None) -> None:
        if trend_id is None:
            self.original_text.setText(self._empty_source_text)
            self.original_meta.setText("")
            self.ai_note.setText("")
            self.topic_badge.setText("—")
            return
        trend = self.context.trends.get(trend_id)
        if trend is None:
            return
        self.current_trend_id = trend.id
        self.original_text.setText(trend.text or "—")
        metrics = (
            f"♥ {format_count(trend.likes)} · ◌ {format_count(trend.replies)} · "
            f"⇄ {format_count(trend.reposts)} · ◉ {format_count(trend.views)}"
        )
        if not trend.has_metrics:
            metrics += " · публичные метрики недоступны"
        self.original_meta.setText(
            f"@{trend.author_username} · {trend.trend_score:.0f}/100 · {metrics}"
        )
        self.ai_note.setText(("AI-разбор: " + trend.ai_notes) if trend.ai_notes else "")
        self.topic_badge.setText(TOPIC_LABELS.get(trend.topic, trend.topic))
        self.topic_badge.set_tone("accent")

    def _load_variants(self) -> None:
        clear_layout(self.variants_layout)
        if self.current_trend_id is None:
            self.variants_layout.addWidget(
                EmptyState("Нет источника для генерации", self._empty_source_text)
            )
            return
        variants = self.context.generation.latest_batch(self.current_trend_id)
        if not variants:
            self.variants_layout.addWidget(
                EmptyState(
                    "Вариантов пока нет",
                    "Нажмите «Сгенерировать 3 варианта». Тексты можно будет отредактировать "
                    "перед сохранением или публикацией.",
                )
            )
            return
        for post in variants:
            self.variants_layout.addWidget(self._build_variant(post))

    def _build_variant(self, post) -> QWidget:
        card = Card()
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 15, 18, 15)
        layout.setSpacing(8)
        top = QHBoxLayout()
        number = QLabel(f"ВАРИАНТ {post.variant_index}")
        number.setObjectName("small")
        number.setStyleSheet("letter-spacing:1px;font-weight:800;color:#e07a5f;")
        top.addWidget(number)
        angle = QLabel(post.angle or "без названия")
        angle.setObjectName("muted")
        top.addWidget(angle)
        top.addStretch()
        top.addWidget(Badge("AI" if post.source == "ai" else "ЛОКАЛЬНО", "sage" if post.source == "ai" else "gold"))
        if post.originality_score is not None:
            top.addWidget(Badge(f"оригинальность {post.originality_score * 100:.0f}%", "blue"))
        status_tone = {
            "draft": "muted",
            "saved": "sage",
            "selected": "sage",
            "scheduled": "gold",
            "awaiting_approval": "gold",
            "published": "sage",
            "failed": "danger",
            "rejected": "danger",
            "uncertain": "danger",
        }.get(post.status, "muted")
        top.addWidget(Badge(VARIANT_STATUS_LABELS.get(post.status, post.status), status_tone))
        layout.addLayout(top)

        editor = QTextEdit()
        editor.setPlainText(post.text)
        editor.setMinimumHeight(118)
        editor.setMaximumHeight(180)
        locked = post.status in {"published", "publishing", "uncertain"}
        editor.setReadOnly(locked)
        layout.addWidget(editor)
        counter = QLabel()
        counter.setObjectName("small")

        def update_counter() -> None:
            length = len(editor.toPlainText())
            counter.setText(f"{length} / 500")
            counter.setStyleSheet("color:#ef8a87;" if length > 500 else "color:#8f867b;")

        editor.textChanged.connect(update_counter)
        update_counter()
        counter_row = QHBoxLayout()
        counter_row.addWidget(counter)
        counter_row.addStretch()
        if post.rationale:
            rationale = QLabel(post.rationale)
            rationale.setObjectName("small")
            rationale.setWordWrap(True)
            counter_row.addWidget(rationale, 1)
        layout.addLayout(counter_row)

        actions = QHBoxLayout()
        actions.setSpacing(7)
        copy = QPushButton("Копировать")
        copy.setObjectName("ghost")
        copy.clicked.connect(
            lambda _=False, text_editor=editor: QApplication.clipboard().setText(
                text_editor.toPlainText()
            )
        )
        actions.addWidget(copy)
        save = QPushButton("Сохранить")
        save.setEnabled(not locked)
        save.clicked.connect(
            lambda _=False, pid=post.id, ed=editor: self._save_text(pid, ed, "saved")
        )
        actions.addWidget(save)
        reject = QPushButton("Отклонить")
        reject.setObjectName("ghost")
        reject.setEnabled(not locked)
        reject.clicked.connect(lambda _=False, pid=post.id: self._reject(pid))
        actions.addWidget(reject)
        actions.addStretch()
        schedule = QPushButton("В очередь")
        schedule.setObjectName("secondary")
        schedule.setEnabled(not locked and post.status != "rejected")
        schedule.clicked.connect(
            lambda _=False, pid=post.id, ed=editor: self._schedule(pid, ed)
        )
        actions.addWidget(schedule)
        publish = QPushButton("Опубликовать")
        publish.setObjectName("primary")
        publish.clicked.connect(
            lambda _=False, pid=post.id, ed=editor: self._publish(pid, ed)
        )
        publish.setEnabled(
            post.status not in {"published", "publishing", "rejected", "uncertain"}
        )
        actions.addWidget(publish)
        layout.addLayout(actions)

        publication = self.context.publishing.for_generated_post(post.id)
        if publication and publication.status in {"scheduled", "awaiting_approval"}:
            hint = QLabel(
                f"В очереди на {local_str(publication.scheduled_at)} · "
                f"{'с подтверждением' if publication.requires_manual_approval else 'автоматически'}"
            )
            hint.setObjectName("small")
            layout.addWidget(hint)
        elif publication and publication.status == "published":
            hint = QLabel(f"Опубликовано {local_str(publication.published_at)}")
            hint.setObjectName("success")
            layout.addWidget(hint)
        elif publication and publication.status == "uncertain":
            hint = QLabel(
                "Результат публикации неизвестен. Проверьте пост в Threads "
                "перед повторной отправкой."
            )
            hint.setObjectName("danger")
            hint.setWordWrap(True)
            hint.setToolTip(publication.last_error or "")
            layout.addWidget(hint)
        return card

    # ---------------------------------------------------------------- actions
    def _current_editor_text(self, editor: QTextEdit) -> str:
        return editor.toPlainText().strip()

    def _save_text(self, post_id: int, editor: QTextEdit, status: str, *, notify: bool = True) -> bool:
        try:
            self.context.generation.update_text(post_id, self._current_editor_text(editor), status=status)
            if notify:
                self.notify("Вариант сохранён.", "success")
            self._load_variants()
            self.signals.data_changed.emit()
            return True
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Сохранение")
            return False

    def _reject(self, post_id: int) -> None:
        try:
            self.context.generation.reject(post_id)
            self._load_variants()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc))

    def _generate(self) -> None:
        if self.current_trend_id is None:
            self.show_error("Сначала выберите тренд-источник.", "Нет идеи")
            return
        trend_id = self.current_trend_id
        self.generate_button.setEnabled(False)
        self.generate_button.setText("Генерирую…")
        self.notify("AI собирает три разных варианта…")

        def done(posts) -> None:
            self.generate_button.setEnabled(True)
            self.generate_button.setText("Сгенерировать 3 варианта")
            self.notify(f"Готово: {len(posts)} варианта.", "success")
            self._load_variants()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.generate_button.setEnabled(True)
            self.generate_button.setText("Сгенерировать 3 варианта")
            self.show_error(message, "Генерация")

        self.run_task(
            lambda: self.context.generation.generate(trend_id, count=3),
            done,
            on_error=failed,
        )

    def _schedule(self, post_id: int, editor: QTextEdit) -> None:
        # Capture the text before saving: saving re-renders the variant cards,
        # which schedules the editor widget for deletion.
        text = self._current_editor_text(editor)
        if not self._save_text(post_id, editor, "saved", notify=False):
            return
        dialog = ScheduleDialog(
            text,
            manual=self.context.settings.get_bool("require_manual_approval", True),
            parent=self,
        )
        if dialog.exec() != ScheduleDialog.DialogCode.Accepted:
            return
        try:
            self.context.publishing.schedule(
                post_id,
                dialog.scheduled_at_utc(),
                requires_manual_approval=dialog.requires_manual_approval,
            )
            self.notify("Пост добавлен в очередь.", "success")
            self._load_variants()
            self.signals.data_changed.emit()
        except Exception as exc:  # noqa: BLE001
            self.show_error(str(exc), "Планирование")

    def _publish(self, post_id: int, editor: QTextEdit) -> None:
        text = self._current_editor_text(editor)
        demo = self.context.settings.get_bool("demo_mode", True)
        if not confirm_publish(self, text, demo=demo):
            return
        if not self._save_text(post_id, editor, "saved", notify=False):
            return
        self.notify("Публикую…")

        def done(publication) -> None:
            self.notify(
                "Демо-публикация создана." if publication.source == "demo" else "Пост опубликован.",
                "success",
            )
            self._load_variants()
            self.signals.data_changed.emit()

        def failed(message: str) -> None:
            self.show_error(message, "Публикация")

        self.run_task(
            lambda: self.context.publishing.publish_now(post_id),
            done,
            on_error=failed,
        )
