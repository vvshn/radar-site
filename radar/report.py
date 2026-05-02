"""
radar/report.py — генерация PDF-отчёта и прогноз остаточного ресурса (RUL).

Экспорт:
  * _predict_rul(health_values)   — линейная экстраполяция до health=0.
    Используется и в /report (лэйбл в таблице), и в /api/data (поля
    rul_status/rul_hours/rul_label), поэтому выделен на module-level.
  * _ensure_font()                — одноразовая регистрация DejaVuSans в
    reportlab. Результат кешируется в state._FONT_AVAILABLE.
  * register(app, limiter)        — вешает роут /report на приложение.

reportlab опционален: _REPORTLAB=False → /report отдаёт 500, PDF-сборка
скипается. Импорты reportlab.* — под guard'ом, чтобы модуль загружался
даже без пакета (совместимо с PR1-поведением web_dashboard).
"""

import logging
import os
import time
from datetime import datetime, timezone
from io import BytesIO
from typing import List

from flask import Flask, jsonify, send_file, session

from radar import config as cfg

from radar import state
from radar import store
from radar.auth import requires_permission
from radar.state import _REPORTLAB

if _REPORTLAB:
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure
    from reportlab.lib import colors
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (Image, Paragraph, SimpleDocTemplate,
                                    Spacer, Table, TableStyle)

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    """Текущее время с явной timezone UTC — для datetimestamp в отчёте."""
    return datetime.now(timezone.utc)


def _predict_rul(health_values: List[float]) -> dict:
    """
    Прогноз остаточного ресурса по сглаженной серии health.

    Возвращает структуру со status:
        ok            — есть прогноз (hours указано)
        insufficient  — мало точек
        stable        — деградации нет (slope ≥ 0)
    """
    n = len(health_values)
    if n < 10:
        return {"status": "insufficient", "hours": None, "label": "Недостаточно данных"}
    x_mean = (n - 1) / 2
    y_mean = sum(health_values) / n
    num = sum((i - x_mean) * (y - y_mean) for i, y in enumerate(health_values))
    den = sum((i - x_mean) ** 2 for i in range(n))
    if den == 0 or num >= 0:
        return {"status": "stable", "hours": None, "label": "Износ не наблюдается"}
    slope_per_step = num / den   # health/шаг
    if health_values[-1] <= 0:
        return {"status": "ok", "hours": 0.0, "label": "≈ 0 ч"}
    steps_to_zero = -health_values[-1] / slope_per_step
    # шаг данных в _history = 1 секунда (DB_WRITE_INTERVAL не влияет на in-memory)
    hours = round(steps_to_zero / 3600.0, 2)
    return {"status": "ok", "hours": hours, "label": f"≈ {hours} ч"}


def _ensure_font() -> bool:
    """Регистрирует DejaVuSans.ttf в reportlab. Кеш — state._FONT_AVAILABLE.

    Ищем шрифт в: matplotlib data → PROJECT_DIR → системные пути Linux.
    Без DejaVu fallback на Helvetica (нет кириллицы, но PDF валидный).
    """
    if state._FONT_AVAILABLE is not None:
        return state._FONT_AVAILABLE
    if not _REPORTLAB:
        state._FONT_AVAILABLE = False
        return False
    try:
        import matplotlib as mpl
        mpl_font = os.path.join(mpl.get_data_path(), "fonts", "ttf", "DejaVuSans.ttf")
        if os.path.exists(mpl_font):
            pdfmetrics.registerFont(TTFont("DejaVu", mpl_font))
            state._FONT_AVAILABLE = True
            return True
    except Exception:
        pass
    for path in [
        os.path.join(cfg.PROJECT_DIR, "DejaVuSans.ttf"),
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/dejavu/DejaVuSans.ttf",
    ]:
        if os.path.exists(path):
            try:
                pdfmetrics.registerFont(TTFont("DejaVu", path))
                state._FONT_AVAILABLE = True
                return True
            except Exception:
                continue
    state._FONT_AVAILABLE = False
    return False


def register(app: Flask, limiter) -> None:
    """Регистрирует /report. limiter — параметром, чтобы не импортировать
    web_dashboard (циклическая зависимость)."""

    @app.route("/report")
    @requires_permission("report")
    @limiter.limit("3 per minute")
    def report():
        if not _REPORTLAB:
            return jsonify({"error": "reportlab не установлен"}), 500
        _ensure_font()
        font_name = "DejaVu" if state._FONT_AVAILABLE else "Helvetica"
        snapshot = store.history_snapshot(cfg.PUMP_ID)
        # Таймер для наблюдения за деградацией рендера под нагрузкой.
        # matplotlib+reportlab CPU-bound, несколько параллельных запросов
        # от engineer'ов могут заметно замедлять процесс — алертим в лог.
        _t_start = time.perf_counter()
        buf = BytesIO()
        doc = SimpleDocTemplate(buf, topMargin=0.5 * inch, bottomMargin=0.5 * inch)
        s  = ParagraphStyle("body", fontName=font_name, fontSize=11, leading=16)
        sh = ParagraphStyle("head", fontName=font_name, fontSize=14, leading=20, spaceAfter=6)
        def p(text, style=s):
            return Paragraph(str(text), style)
        elements = [
            p("Отчёт системы мониторинга РАДАР", sh),
            p(f"Насос: {cfg.PUMP_NAME} ({cfg.PUMP_ID})"),
            p(f"Сформирован: {_utcnow().strftime('%d.%m.%Y %H:%M:%S')} "
              f"| {session.get('name', '—')} ({session.get('role', '—')})"),
            Spacer(1, 12),
        ]
        if snapshot:
            last = snapshot[-1]
            hl   = [r[6] for r in snapshot]
            tbl = Table([
                [p("Параметр"), p("Значение")],
                [p("Индекс состояния"), p(f"{last[6]:.1f} / 100")],
                [p("Статус"), p(last[7])],
                [p("Прогноз ресурса"), p(_predict_rul(hl)["label"])],
                [p("Вибрация (мм/с)"), p(f"{last[1]:.3f}")],
                [p("Температура (°C)"), p(f"{last[2]:.1f}")],
                [p("Давл. нагн. (бар/МПа)"), p(f"{last[3]:.2f} / {last[3]/10:.3f}")],
                [p("Давл. всас. (бар/МПа)"), p(f"{last[4]:.2f} / {last[4]/10:.3f}")],
                [p("Ток (А)"), p(f"{last[5]:.2f}")],
            ], colWidths=[3.5*inch, 2.5*inch])
            tbl.setStyle(TableStyle([
                ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                ("TEXTCOLOR",  (0, 0), (-1, 0), colors.HexColor("#00f5ff")),
                ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.HexColor("#f1f5f9"), colors.white]),
                ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#cbd5e1")),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
                ("LEFTPADDING", (0, 0), (-1, -1), 10),
            ]))
            elements += [tbl, Spacer(1, 18)]
            fig = Figure(figsize=(11, 6))
            FigureCanvasAgg(fig)  # привязка backend — без pyplot
            axes = fig.subplots(2, 2)
            for ax, (idx, label, color) in zip(axes.flatten(), [
                (1, "Вибрация (мм/с)", "#ef4444"), (2, "Температура (°C)", "#f97316"),
                (3, "Давл.нагн. (бар)", "#3b82f6"), (4, "Давл.всас. (бар)", "#10b981"),
            ]):
                ax.plot([r[idx] for r in snapshot], color=color, linewidth=1.3)
                ax.set_title(label, fontsize=9, fontweight="bold")
                ax.grid(alpha=0.25)
                ax.spines["top"].set_visible(False)
                ax.spines["right"].set_visible(False)
            fig.suptitle("Динамика параметров", fontsize=11, fontweight="bold", y=1.01)
            fig.tight_layout()
            img_buf = BytesIO()
            # fig.savefig на Figure, созданном без pyplot, потокобезопасен и
            # поддерживает все kwargs (bbox_inches, facecolor, dpi). Явный
            # canvas привязывает backend и удерживает reference до конца метода.
            fig.savefig(img_buf, format="png", bbox_inches="tight",
                        facecolor="white", dpi=130)
            img_buf.seek(0)
            elements.append(Image(img_buf, width=7*inch, height=4*inch))
        doc.build(elements)
        elapsed = time.perf_counter() - _t_start
        if elapsed > 3.0:
            logger.warning("[report] долгий рендер: %.2fs, snapshot=%d записей",
                           elapsed, len(snapshot))
        else:
            logger.info("[report] %.2fs, snapshot=%d", elapsed, len(snapshot))
        buf.seek(0)
        return send_file(buf, as_attachment=True,
                         download_name=f"radar_report_{_utcnow().strftime('%Y%m%d_%H%M%S')}.pdf",
                         mimetype="application/pdf")
