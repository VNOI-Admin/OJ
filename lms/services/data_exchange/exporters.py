"""Shared tabular exporters (Excel .xlsx, UTF-8 BOM CSV, Unicode Vietnamese ReportLab PDF)."""

import csv
import io
import os
from xml.sax.saxutils import escape as xml_escape

from django.utils import timezone
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from lms.services.math_export import markdown_to_reportlab_markup, sanitize_spreadsheet_cell

_PDF_FONTS_REGISTERED = False
_PDF_FONT_REGULAR = 'Helvetica'
_PDF_FONT_BOLD = 'Helvetica-Bold'


def _ensure_vietnamese_pdf_fonts():
    """Register Unicode Vietnamese TTF fonts (DejaVuSans / NotoSans) once for ReportLab."""
    global _PDF_FONTS_REGISTERED, _PDF_FONT_REGULAR, _PDF_FONT_BOLD
    if _PDF_FONTS_REGISTERED:
        return _PDF_FONT_REGULAR, _PDF_FONT_BOLD

    candidates = [
        (
            'LmsDejaVu',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
            'LmsDejaVu-Bold',
            '/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf',
        ),
        (
            'LmsNotoSans',
            '/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf',
            'LmsNotoSans-Bold',
            '/usr/share/fonts/truetype/noto/NotoSans-Bold.ttf',
        ),
        (
            'LmsLiberation',
            '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
            'LmsLiberation-Bold',
            '/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf',
        ),
    ]
    for reg_name, reg_path, bold_name, bold_path in candidates:
        if os.path.isfile(reg_path):
            try:
                pdfmetrics.registerFont(TTFont(reg_name, reg_path))
                _PDF_FONT_REGULAR = reg_name
                if os.path.isfile(bold_path):
                    pdfmetrics.registerFont(TTFont(bold_name, bold_path))
                    _PDF_FONT_BOLD = bold_name
                else:
                    _PDF_FONT_BOLD = reg_name
                break
            except Exception:
                continue
    _PDF_FONTS_REGISTERED = True
    return _PDF_FONT_REGULAR, _PDF_FONT_BOLD


def export_tabular_xlsx(title, headers, rows, *, subtitle='', sheet_name='DuLieu', col_widths=None):
    """Export tabular data into a polished Excel (.xlsx) workbook with frozen header and auto-sizing."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = (sheet_name or 'DuLieu')[:31]

    hdr_fill = PatternFill(start_color='1E3A8A', end_color='1E3A8A', fill_type='solid')
    hdr_font = Font(color='FFFFFF', bold=True, size=10)
    zebra_fill = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')
    thin = Side(border_style='thin', color='E2E8F0')
    cell_border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append([title])
    ws['A1'].font = Font(size=13, bold=True, color='0F172A')
    stamp = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    sub_line = subtitle or f'Xuất từ CSOJ LMS lúc {stamp} · Tổng số: {len(rows)} bản ghi'
    ws.append([sub_line])
    ws['A2'].font = Font(size=9, italic=True, color='475569')
    ws.append([])

    ws.append(list(headers))
    for col_idx in range(1, len(headers) + 1):
        c = ws.cell(row=4, column=col_idx)
        c.fill = hdr_fill
        c.font = hdr_font
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
        c.border = cell_border
    ws.row_dimensions[4].height = 24

    for r_idx, row in enumerate(rows, start=5):
        ws.append([sanitize_spreadsheet_cell(cell) if cell is not None else '' for cell in row])
        for c_idx in range(1, len(headers) + 1):
            c = ws.cell(row=r_idx, column=c_idx)
            c.border = cell_border
            c.alignment = Alignment(vertical='top', wrap_text=True)
            if r_idx % 2 == 0:
                c.fill = zebra_fill

    ws.freeze_panes = 'A5'

    for col_idx, col in enumerate(ws.columns):
        if col_widths and col_idx < len(col_widths) and col_widths[col_idx]:
            ws.column_dimensions[col[0].column_letter].width = col_widths[col_idx]
        else:
            max_len = max((len(str(c.value or '')) for c in col[3:]), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max(max_len + 4, 12), 46)

    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def export_tabular_csv(headers, rows):
    """Export UTF-8 with BOM CSV (Formula-Injection safe) so Vietnamese text opens cleanly in Excel & LibreOffice."""
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow([sanitize_spreadsheet_cell(h) for h in headers])
    for row in rows:
        writer.writerow(['' if v is None else str(sanitize_spreadsheet_cell(v)) for v in row])
    return ('\ufeff' + buf.getvalue()).encode('utf-8')


def export_tabular_pdf(title, headers, rows, *, subtitle='', col_widths_ratio=None, force_landscape=None):
    """Export tabular data into a crisp, Unicode-Vietnamese ReportLab PDF with auto-wrap & page numbers."""
    font_reg, font_bold = _ensure_vietnamese_pdf_fonts()
    use_landscape = force_landscape if force_landscape is not None else (len(headers) >= 6)
    page_size = landscape(A4) if use_landscape else A4

    buf = io.BytesIO()
    margin = 12 * mm
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=margin,
        rightMargin=margin,
        topMargin=14 * mm,
        bottomMargin=14 * mm,
        title=title,
    )

    styles = getSampleStyleSheet()
    style_title = ParagraphStyle(
        'LmsPdfTitle',
        parent=styles['Heading2'],
        fontName=font_bold,
        fontSize=13,
        leading=17,
        textColor=colors.HexColor('#0F172A'),
        spaceAfter=3,
    )
    style_sub = ParagraphStyle(
        'LmsPdfSub',
        parent=styles['Normal'],
        fontName=font_reg,
        fontSize=8.5,
        leading=12,
        textColor=colors.HexColor('#475569'),
        spaceAfter=8,
    )
    style_hdr = ParagraphStyle(
        'LmsPdfHdr',
        parent=styles['Normal'],
        fontName=font_bold,
        fontSize=8 if len(headers) >= 9 else 8.5,
        leading=10.5,
        textColor=colors.white,
    )
    style_cell = ParagraphStyle(
        'LmsPdfCell',
        parent=styles['Normal'],
        fontName=font_reg,
        fontSize=7.5 if len(headers) >= 9 else 8.2,
        leading=10,
        textColor=colors.HexColor('#1E293B'),
    )

    stamp = timezone.localtime().strftime('%d/%m/%Y %H:%M')
    sub_line = subtitle or f'Xuất từ CSOJ LMS lúc {stamp} · Tổng số: {len(rows)} bản ghi'

    story = [
        Paragraph(xml_escape(str(title)), style_title),
        Paragraph(xml_escape(str(sub_line)), style_sub),
    ]

    if not rows:
        story.append(Spacer(1, 6))
        story.append(Paragraph('Không có dữ liệu phù hợp bộ lọc hiện tại.', style_cell))
    else:
        avail_w = page_size[0] - 2 * margin
        num_cols = max(len(headers), 1)
        if col_widths_ratio and len(col_widths_ratio) == num_cols:
            total_r = sum(col_widths_ratio) or num_cols
            widths = [avail_w * (r / total_r) for r in col_widths_ratio]
        else:
            # Estimate relative weights from header + sample cell lengths
            weights = []
            sample_rows = rows[:40]
            for c_idx in range(num_cols):
                h_len = len(str(headers[c_idx]))
                c_max = max((len(str(r[c_idx] or '')) for r in sample_rows if c_idx < len(r)), default=6)
                weights.append(min(max(h_len, min(c_max, 36)), 38))
            total_w = sum(weights) or num_cols
            widths = [avail_w * (w / total_w) for w in weights]

        table_data = [[Paragraph(xml_escape(str(h)), style_hdr) for h in headers]]
        for r in rows:
            row_cells = []
            for c_idx in range(num_cols):
                val = r[c_idx] if c_idx < len(r) else ''
                text = '' if val is None else str(val)
                if len(text) > 300:
                    text = text[:297] + '...'
                row_cells.append(Paragraph(markdown_to_reportlab_markup(text), style_cell))
            table_data.append(row_cells)

        tbl = Table(table_data, colWidths=widths, repeatRows=1)
        tbl.setStyle(TableStyle([
            ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#1E3A8A')),
            ('TEXTCOLOR', (0, 0), (-1, 0), colors.white),
            ('VALIGN', (0, 0), (-1, -1), 'TOP'),
            ('GRID', (0, 0), (-1, -1), 0.35, colors.HexColor('#CBD5E1')),
            ('ROWBACKGROUNDS', (0, 1), (-1, -1), [colors.white, colors.HexColor('#F8FAFC')]),
            ('LEFTPADDING', (0, 0), (-1, -1), 4),
            ('RIGHTPADDING', (0, 0), (-1, -1), 4),
            ('TOPPADDING', (0, 0), (-1, -1), 4),
            ('BOTTOMPADDING', (0, 0), (-1, -1), 4),
        ]))
        story.append(tbl)

    def _draw_footer(canvas, doc_obj):
        canvas.saveState()
        canvas.setFont(font_reg, 7.5)
        canvas.setFillColor(colors.HexColor('#64748B'))
        canvas.drawString(margin, 8 * mm, f'CSOJ LMS · {stamp}')
        canvas.drawRightString(page_size[0] - margin, 8 * mm, f'Trang {doc_obj.page}')
        canvas.restoreState()

    doc.build(story, onFirstPage=_draw_footer, onLaterPages=_draw_footer)
    return buf.getvalue()
