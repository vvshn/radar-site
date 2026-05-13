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
    from reportlab.lib.enums import TA_CENTER, TA_LEFT, TA_RIGHT
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.lib.units import inch, mm
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import (
        HRFlowable,
        Image,
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

logger = logging.getLogger(__name__)

# ── Цветовая палитра Command Center ──────────────────────────────────────────

_C_TEAL = colors.HexColor("#00c9a7")
_C_GREEN = colors.HexColor("#00c9a7")
_C_AMBER = colors.HexColor("#f0a500")
_C_RED = colors.HexColor("#ff4757")
_C_HEADER_BG = colors.HexColor("#0e1218")
_C_THDR_BG = colors.HexColor("#f0f4f8")
_C_ALT_ROW = colors.HexColor("#f8fafc")
_C_GRID = colors.HexColor("#e2e8f0")
_C_TEXT = colors.HexColor("#1a2332")
_C_TEXT2 = colors.HexColor("#64748b")
_C_TEXT3 = colors.HexColor("#94a3b8")
_C_WHITE = colors.white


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
    slope_per_step = num / den
    if health_values[-1] <= 0:
        return {"status": "ok", "hours": 0.0, "label": "≈ 0 ч"}
    steps_to_zero = -health_values[-1] / slope_per_step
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

        mpl_font = os.path.join(
            mpl.get_data_path(), "fonts", "ttf", "DejaVuSans.ttf"
        )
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


def _health_color(value: float) -> colors.HexColor:
    if value >= 80:
        return _C_GREEN
    if value >= 60:
        return _C_AMBER
    return _C_RED


# ── Стили ────────────────────────────────────────────────────────────────────


def _make_styles(font: str) -> dict:
    """Создаёт набор ParagraphStyle для отчёта."""
    return {
        "title": ParagraphStyle(
            "title", fontName=font, fontSize=16, leading=22, textColor=_C_TEXT
        ),
        "subtitle": ParagraphStyle(
            "subtitle",
            fontName=font,
            fontSize=9,
            leading=13,
            textColor=_C_TEXT2,
        ),
        "section": ParagraphStyle(
            "section",
            fontName=font,
            fontSize=11,
            leading=16,
            textColor=_C_TEAL,
            spaceBefore=14,
            spaceAfter=6,
        ),
        "body": ParagraphStyle(
            "body", fontName=font, fontSize=9, leading=13, textColor=_C_TEXT
        ),
        "small": ParagraphStyle(
            "small", fontName=font, fontSize=7.5, leading=10, textColor=_C_TEXT3
        ),
        "th": ParagraphStyle(
            "th",
            fontName=font,
            fontSize=8,
            leading=11,
            textColor=_C_TEXT2,
            alignment=TA_LEFT,
        ),
        "td": ParagraphStyle(
            "td", fontName=font, fontSize=9, leading=13, textColor=_C_TEXT
        ),
        "td2": ParagraphStyle(
            "td2", fontName=font, fontSize=9, leading=13, textColor=_C_TEXT2
        ),
        "td_bold": ParagraphStyle(
            "td_bold", fontName=font, fontSize=9, leading=13, textColor=_C_TEXT
        ),
        "big_number": ParagraphStyle(
            "big_number",
            fontName=font,
            fontSize=22,
            leading=26,
            textColor=_C_TEXT,
            alignment=TA_CENTER,
        ),
        "big_label": ParagraphStyle(
            "big_label",
            fontName=font,
            fontSize=7,
            leading=10,
            textColor=_C_TEXT3,
            alignment=TA_CENTER,
        ),
        "kpi_value": ParagraphStyle(
            "kpi_value",
            fontName=font,
            fontSize=13,
            leading=17,
            textColor=_C_TEXT,
            alignment=TA_CENTER,
        ),
        "kpi_label": ParagraphStyle(
            "kpi_label",
            fontName=font,
            fontSize=6.5,
            leading=9,
            textColor=_C_TEXT3,
            alignment=TA_CENTER,
        ),
        "footer": ParagraphStyle(
            "footer",
            fontName=font,
            fontSize=7,
            leading=10,
            textColor=_C_TEXT3,
        ),
        "event_td": ParagraphStyle(
            "event_td",
            fontName=font,
            fontSize=8,
            leading=11,
            textColor=_C_TEXT2,
        ),
    }


# ── Отрисовка графиков ───────────────────────────────────────────────────────

_CHART_CONFIG = [
    (1, "Вибрация (мм/с)", "#ef4444"),
    (2, "Температура (°C)", "#f97316"),
    (3, "Давл. нагнетания (бар)", "#3b82f6"),
    (4, "Давл. всасывания (бар)", "#10b981"),
]


def _build_charts(snapshot: list, font: str) -> BytesIO:
    """Строит 2x2 сетку графиков с улучшенным стилизованием."""
    fig = Figure(figsize=(10.5, 5.5), facecolor="white")
    FigureCanvasAgg(fig)
    axes = fig.subplots(2, 2)

    for ax, (idx, label, color) in zip(axes.flatten(), _CHART_CONFIG):
        data = [r[idx] for r in snapshot]
        ax.plot(data, color=color, linewidth=1.2, alpha=0.9)
        # Маркер последней точки
        ax.plot(
            len(data) - 1,
            data[-1],
            "o",
            color=color,
            markersize=5,
            markerfacecolor="white",
            markeredgewidth=1.5,
            zorder=5,
        )
        ax.set_title(label, fontsize=9, fontweight="bold", color="#1a2332", pad=8)
        ax.set_facecolor("#f8fafc")
        ax.grid(alpha=0.3, color="#cbd5e1", linewidth=0.5)
        ax.spines["top"].set_visible(False)
        ax.spines["right"].set_visible(False)
        ax.spines["bottom"].set_color("#e2e8f0")
        ax.spines["left"].set_color("#e2e8f0")
        ax.tick_params(labelsize=7, colors="#94a3b8")

    fig.tight_layout(pad=1.5)
    img_buf = BytesIO()
    fig.savefig(
        img_buf,
        format="png",
        bbox_inches="tight",
        facecolor="white",
        dpi=140,
        pad_inches=0.2,
    )
    img_buf.seek(0)
    return img_buf


# ── Загрузка событий ─────────────────────────────────────────────────────────


def _fetch_events(pump_id: str, limit: int = 15) -> list:
    """Получает последние события из БД. При ошибке возвращает пустой список."""
    try:
        from radar.database import get_db, q

        with get_db() as cur:
            cur.execute(
                q(
                    "SELECT time, type, message FROM events "
                    "WHERE pump_id = %s ORDER BY id DESC LIMIT %s"
                ),
                (pump_id, limit),
            )
            return cur.fetchall()
    except Exception:
        logger.debug("[report] события недоступны", exc_info=True)
        return []


# ── Разделитель секций ────────────────────────────────────────────────────────


def _section_divider() -> HRFlowable:
    return HRFlowable(
        width="100%",
        thickness=0.5,
        color=_C_GRID,
        spaceBefore=6,
        spaceAfter=6,
    )


# ── Роут ─────────────────────────────────────────────────────────────────────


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
        font = "DejaVu" if state._FONT_AVAILABLE else "Helvetica"
        st = _make_styles(font)
        snapshot = store.history_snapshot(cfg.PUMP_ID)

        _t_start = time.perf_counter()
        buf = BytesIO()
        doc = SimpleDocTemplate(
            buf,
            topMargin=0.5 * inch,
            bottomMargin=0.5 * inch,
            leftMargin=0.6 * inch,
            rightMargin=0.6 * inch,
        )

        p = lambda text, style=st["body"]: Paragraph(str(text), style)
        elements: list = []

        # ── Шапка ──────────────────────────────────────────────────────
        header_table = Table(
            [
                [
                    Paragraph("РАДАР", st["title"]),
                    Paragraph(
                        f"{_utcnow().strftime('%d.%m.%Y %H:%M:%S')} UTC",
                        ParagraphStyle(
                            "hdr_r",
                            fontName=font,
                            fontSize=8,
                            leading=11,
                            textColor=_C_TEXT3,
                            alignment=TA_RIGHT,
                        ),
                    ),
                ],
                [
                    Paragraph("Система предиктивного мониторинга", st["subtitle"]),
                    Paragraph(
                        f"{session.get('name', '—')} ({session.get('role', '—')})",
                        ParagraphStyle(
                            "hdr_r2",
                            fontName=font,
                            fontSize=8,
                            leading=11,
                            textColor=_C_TEXT3,
                            alignment=TA_RIGHT,
                        ),
                    ),
                ],
            ],
            colWidths=[4.2 * inch, 3.0 * inch],
        )
        header_table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ]
            )
        )
        elements += [
            header_table,
            Spacer(1, 4),
            HRFlowable(
                width="100%", thickness=1.5, color=_C_TEAL, spaceAfter=10
            ),
        ]

        # ── Насос ──────────────────────────────────────────────────────
        pump_info = Table(
            [
                [
                    Paragraph(
                        f"Насос: <b>{cfg.PUMP_NAME}</b>", st["body"]
                    ),
                    Paragraph(
                        f"ID: {cfg.PUMP_ID}", st["td2"]
                    ),
                ]
            ],
            colWidths=[4.5 * inch, 2.7 * inch],
        )
        pump_info.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                    ("TOPPADDING", (0, 0), (-1, -1), 2),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
                ]
            )
        )
        elements += [pump_info, Spacer(1, 8)]

        if snapshot:
            last = snapshot[-1]
            health = last[6]
            status_text = last[7]
            hl = [r[6] for r in snapshot]
            rul = _predict_rul(hl)

            # ── Сводная панель ─────────────────────────────────────────
            elements.append(Paragraph("Сводка состояния", st["section"]))
            elements.append(_section_divider())

            hc = _health_color(health)

            # Здоровье — большая цифра
            health_cell = Paragraph(
                f'<font color="{hc.hexval()}">{health:.1f}</font>',
                st["big_number"],
            )
            health_label = Paragraph("из 100", st["big_label"])

            # Статус
            status_style = ParagraphStyle(
                "status_badge",
                fontName=font,
                fontSize=10,
                leading=14,
                textColor=_C_WHITE,
                alignment=TA_CENTER,
            )
            sc = _C_RED if "аварий" in status_text.lower() or "critical" in status_text.lower() else (
                _C_AMBER if "вниман" in status_text.lower() or "warning" in status_text.lower() else _C_GREEN
            )
            status_cell = Paragraph(
                f'<font color="{sc.hexval()}"><b>{status_text}</b></font>',
                ParagraphStyle(
                    "status_text",
                    fontName=font,
                    fontSize=11,
                    leading=15,
                    textColor=sc,
                    alignment=TA_CENTER,
                ),
            )
            status_label = Paragraph("Статус", st["big_label"])

            # Прогноз ресурса
            rul_style = ParagraphStyle(
                "rul_val",
                fontName=font,
                fontSize=13,
                leading=17,
                textColor=_C_TEAL,
                alignment=TA_CENTER,
            )
            rul_cell = Paragraph(rul["label"], rul_style)
            rul_label = Paragraph("Прогноз ресурса", st["big_label"])

            summary = Table(
                [
                    [health_cell, status_cell, rul_cell],
                    [health_label, status_label, rul_label],
                ],
                colWidths=[2.3 * inch, 2.3 * inch, 2.3 * inch],
            )
            summary.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("TOPPADDING", (0, 0), (-1, 0), 10),
                        ("BOTTOMPADDING", (0, 0), (-1, 0), 2),
                        ("TOPPADDING", (0, 1), (-1, 1), 0),
                        ("BOTTOMPADDING", (0, 1), (-1, 1), 8),
                        (
                            "BACKGROUND",
                            (0, 0),
                            (-1, -1),
                            colors.HexColor("#f8fafc"),
                        ),
                        ("BOX", (0, 0), (-1, -1), 0.5, _C_GRID),
                        (
                            "LINEAFTER",
                            (0, 0),
                            (-2, -1),
                            0.5,
                            _C_GRID,
                        ),
                    ]
                )
            )
            elements += [summary, Spacer(1, 6)]

            # ── KPI-карточки ────────────────────────────────────────────
            kpi_data = [
                ("Вибрация", f"{last[1]:.3f}", "мм/с"),
                ("Температура", f"{last[2]:.1f}", "°C"),
                ("Ток", f"{last[5]:.2f}", "А"),
            ]
            kpi_cells_val = []
            kpi_cells_lbl = []
            for name, val, unit in kpi_data:
                kpi_cells_val.append(
                    Paragraph(f"{val} <font size='7' color='{_C_TEXT3.hexval()}'>{unit}</font>", st["kpi_value"])
                )
                kpi_cells_lbl.append(Paragraph(name.upper(), st["kpi_label"]))

            kpi_table = Table(
                [kpi_cells_val, kpi_cells_lbl],
                colWidths=[2.3 * inch, 2.3 * inch, 2.3 * inch],
            )
            kpi_table.setStyle(
                TableStyle(
                    [
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                        ("TOPPADDING", (0, 0), (-1, 0), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, 0), 1),
                        ("TOPPADDING", (0, 1), (-1, 1), 0),
                        ("BOTTOMPADDING", (0, 1), (-1, 1), 6),
                        (
                            "BACKGROUND",
                            (0, 0),
                            (-1, -1),
                            colors.HexColor("#f8fafc"),
                        ),
                        ("BOX", (0, 0), (-1, -1), 0.5, _C_GRID),
                        (
                            "LINEAFTER",
                            (0, 0),
                            (-2, -1),
                            0.5,
                            _C_GRID,
                        ),
                    ]
                )
            )
            elements += [kpi_table, Spacer(1, 10)]

            # ── Таблица параметров ──────────────────────────────────────
            elements.append(Paragraph("Параметры насоса", st["section"]))
            elements.append(_section_divider())

            params = [
                ("Индекс состояния", f"{health:.1f} / 100"),
                ("Статус", status_text),
                ("Прогноз ресурса", rul["label"]),
                ("Вибрация", f"{last[1]:.3f} мм/с"),
                ("Температура", f"{last[2]:.1f} °C"),
                ("Давление нагнетания", f"{last[3]:.2f} бар / {last[3]/10:.3f} МПа"),
                ("Давление всасывания", f"{last[4]:.2f} бар / {last[4]/10:.3f} МПа"),
                ("Ток потребления", f"{last[5]:.2f} А"),
            ]
            tbl_data = [
                [
                    Paragraph("ПАРАМЕТР", st["th"]),
                    Paragraph("ЗНАЧЕНИЕ", st["th"]),
                ]
            ]
            for name, val in params:
                tbl_data.append([p(name, st["td2"]), p(val, st["td_bold"])])

            tbl = Table(tbl_data, colWidths=[3.2 * inch, 4.0 * inch])
            tbl.setStyle(
                TableStyle(
                    [
                        (
                            "BACKGROUND",
                            (0, 0),
                            (-1, 0),
                            _C_THDR_BG,
                        ),
                        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [_C_WHITE, _C_ALT_ROW]),
                        ("GRID", (0, 0), (-1, -1), 0.4, _C_GRID),
                        (
                            "LINEBELOW",
                            (0, 0),
                            (-1, 0),
                            1,
                            _C_TEAL,
                        ),
                        ("TOPPADDING", (0, 0), (-1, -1), 6),
                        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                        ("LEFTPADDING", (0, 0), (-1, -1), 10),
                        ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ]
                )
            )
            elements += [tbl, Spacer(1, 10)]

            # ── Графики ─────────────────────────────────────────────────
            elements.append(Paragraph("Динамика параметров", st["section"]))
            elements.append(_section_divider())

            img_buf = _build_charts(snapshot, font)
            elements.append(
                Image(img_buf, width=6.8 * inch, height=3.6 * inch)
            )
            elements.append(Spacer(1, 10))

            # ── Последние события ───────────────────────────────────────
            events = _fetch_events(cfg.PUMP_ID, limit=15)
            if events:
                elements.append(
                    Paragraph("Последние события", st["section"])
                )
                elements.append(_section_divider())

                evt_data = [
                    [
                        Paragraph("ВРЕМЯ", st["th"]),
                        Paragraph("ТИП", st["th"]),
                        Paragraph("СООБЩЕНИЕ", st["th"]),
                    ]
                ]
                for row in events:
                    r = dict(row) if hasattr(row, "keys") else {
                        "time": row[0],
                        "type": row[1],
                        "message": row[2],
                    }
                    evt_data.append(
                        [
                            Paragraph(str(r["time"]), st["event_td"]),
                            Paragraph(str(r["type"]), st["event_td"]),
                            Paragraph(str(r["message"]), st["event_td"]),
                        ]
                    )

                evt_tbl = Table(
                    evt_data, colWidths=[1.0 * inch, 1.2 * inch, 5.0 * inch]
                )
                evt_tbl.setStyle(
                    TableStyle(
                        [
                            ("BACKGROUND", (0, 0), (-1, 0), _C_THDR_BG),
                            (
                                "ROWBACKGROUNDS",
                                (0, 1),
                                (-1, -1),
                                [_C_WHITE, _C_ALT_ROW],
                            ),
                            ("GRID", (0, 0), (-1, -1), 0.3, _C_GRID),
                            ("TOPPADDING", (0, 0), (-1, -1), 4),
                            ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                            ("LEFTPADDING", (0, 0), (-1, -1), 8),
                            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                        ]
                    )
                )
                elements.append(evt_tbl)

        else:
            elements.append(
                Paragraph("Нет данных для отображения", st["body"])
            )

        # ── Футер ──────────────────────────────────────────────────────
        elements += [
            Spacer(1, 16),
            HRFlowable(
                width="100%", thickness=0.5, color=_C_GRID, spaceAfter=6
            ),
            Table(
                [
                    [
                        Paragraph(
                            "RADAR Predictive Monitoring System",
                            st["footer"],
                        ),
                        Paragraph(
                            f"Стр. 1 | {_utcnow().strftime('%d.%m.%Y %H:%M')}",
                            ParagraphStyle(
                                "foot_r",
                                fontName=font,
                                fontSize=7,
                                leading=10,
                                textColor=_C_TEXT3,
                                alignment=TA_RIGHT,
                            ),
                        ),
                    ]
                ],
                colWidths=[4.5 * inch, 2.7 * inch],
            ),
        ]

        doc.build(elements)
        elapsed = time.perf_counter() - _t_start
        if elapsed > 3.0:
            logger.warning(
                "[report] долгий рендер: %.2fs, snapshot=%d записей",
                elapsed,
                len(snapshot),
            )
        else:
            logger.info("[report] %.2fs, snapshot=%d", elapsed, len(snapshot))
        buf.seek(0)
        return send_file(
            buf,
            as_attachment=True,
            download_name=f"radar_report_{_utcnow().strftime('%Y%m%d_%H%M%S')}.pdf",
            mimetype="application/pdf",
        )
