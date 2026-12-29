import io
import os
import re
import zipfile
from datetime import date, datetime
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple, Union

import pandas as pd
from docx import Document
from docx.enum.table import WD_ALIGN_VERTICAL
from docx.enum.text import WD_ALIGN_PARAGRAPH
from docx.oxml import OxmlElement
from docx.oxml.ns import qn
from docx.shared import Pt

# ==============================================================================
# CẤU HÌNH ĐƯỜNG DẪN FILE MẪU TRẮNG & BẢNG MÃ NHÓM XÉT NGHIỆM
# ==============================================================================
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

DEFAULT_TEMPLATE_CANDIDATES = [
    os.path.join(BASE_DIR, "templates", "XN.QL.BM.035.04_blank.docx"),
    os.path.join(BASE_DIR, "templates", "XN.QL.BM.035.04 BẢNG LỰA CHỌN LUẬT NỘI KIỂM A1C G11.docx"),
    os.path.join(BASE_DIR, "XN.QL.BM.035.04_blank.docx"),
]

SPECIALTY_OPTIONS = [
    "Sinh hóa",
    "Miễn dịch",
    "HbA1c",
    "Huyết học",
    "Đông máu",
    "Khác",
]

SPECIALTY_SHORT_CODE = {
    "Sinh hóa": "SH",
    "Miễn dịch": "MD",
    "HbA1c": "A1C",
    "Huyết học": "HH",
    "Đông máu": "DM",
    "Khác": "XN",
}

IMMUNO_ANALYTE_KEYWORDS = {
    "TSH", "FT3", "FT4", "T3", "T4", "AFP", "CEA", "PSA", "FPSA", "TPSA",
    "CA 125", "CA125", "CA 15-3", "CA15-3", "CA 19-9", "CA19-9", "CA 72-4",
    "FERRITIN", "FER", "B-HCG", "BHCG", "HCG", "TROPONIN", "TNI", "TNT",
    "HS-TNI", "HS-TNT", "PROCALCITONIN", "PCT", "INSULIN", "CORTISOL",
    "PROLACTIN", "FSH", "LH", "ESTRADIOL", "E2", "PROGESTERONE", "TESTOSTERONE",
    "VITAMIN D", "25-OH VIT D", "VIT B12", "FOLATE", "ANTI-TPO", "ANTI-TG",
    "HBSAG", "ANTI-HBS", "ANTI-HCV", "HIV", "NT-PROBNP", "BNP", "CYFRA 21-1",
    "HE4", "PTH", "C-PEPTIDE", "DHEA-S", "AMH", "IGE",
}

HEME_ANALYTE_KEYWORDS = {
    "HB", "HGB", "RBC", "RBC-OPT", "RBC-IMP", "RBC-O", "RBC-I",
    "WBC", "WBC-OPT", "WBC-IMP", "WBC-O", "WBC-I",
    "PLT", "PLT-OPT", "PLT-IMP", "PLT-O", "PLT-I", "PLT-F",
    "HCT", "MCV", "MCH", "MCHC", "RDW", "RDW-CV", "RDW-SD", "MPV",
}

COAG_ANALYTE_KEYWORDS = {
    "PT", "INR", "APTT", "FIB", "FIBRINOGEN", "TT", "D-DIMER",
}

# Bảng ánh xạ từ mã viết tắt / ký hiệu ngoại kiểm (VEQAS) sang tên thông dụng in trên biểu mẫu Word
COMMON_ANALYTE_DISPLAY_NAMES: Dict[str, str] = {
    # Huyết học
    "HB": "Hemoglobin",
    "HGB": "Hemoglobin",
    "HB-OPT": "Hemoglobin",
    "RBC": "RBC",
    "RBC-OPT": "RBC",
    "RBC-IMP": "RBC",
    "RBC-O": "RBC",
    "RBC-I": "RBC",
    "WBC": "WBC",
    "WBC-OPT": "WBC",
    "WBC-IMP": "WBC",
    "WBC-O": "WBC",
    "WBC-I": "WBC",
    "PLT": "PLT",
    "PLT-OPT": "PLT",
    "PLT-IMP": "PLT",
    "PLT-O": "PLT",
    "PLT-I": "PLT",
    "PLT-F": "PLT",
    "HCT": "HCT",
    "MCV": "MCV",
    "MCH": "MCH",
    "MCHC": "MCHC",
    "RDW": "RDW",
    "RDW-CV": "RDW-CV",
    "RDW-SD": "RDW-SD",
    "MPV": "MPV",
    # Sinh hóa
    "PROT": "Protein",
    "PRO": "Protein",
    "TP": "Protein",
    "TPROT": "Protein",
    "TP2": "Protein",
    "ALB": "Albumin",
    "ALBU": "Albumin",
    "GLU": "Glucose",
    "GLUC": "Glucose",
    "GLUC3": "Glucose",
    "URE": "Urea",
    "UREA": "Urea",
    "UREL": "Urea",
    "BUN": "BUN",
    "CRE": "Creatinine",
    "CREA": "Creatinine",
    "CREAT": "Creatinine",
    "CREJ2": "Creatinine",
    "CREP2": "Creatinine",
    "UA": "Acid Uric",
    "URIC": "Acid Uric",
    "UA2": "Acid Uric",
    "CHOL": "Cholesterol",
    "CHOL2": "Cholesterol",
    "TC": "Cholesterol",
    "TCHO": "Cholesterol",
    "TRIG": "Triglyceride",
    "TRIGL": "Triglyceride",
    "TG": "Triglyceride",
    "HDL": "HDL-C",
    "HDL-C": "HDL-C",
    "HDLC": "HDL-C",
    "HDLC4": "HDL-C",
    "LDL": "LDL-C",
    "LDL-C": "LDL-C",
    "LDLC": "LDL-C",
    "LDLC3": "LDL-C",
    "TBIL": "Bilirubin TP",
    "BIL-T": "Bilirubin TP",
    "BILT": "Bilirubin TP",
    "BILT3": "Bilirubin TP",
    "DBIL": "Bilirubin TT",
    "BIL-D": "Bilirubin TT",
    "BILD": "Bilirubin TT",
    "BILD2": "Bilirubin TT",
    "ALT": "ALT",
    "GPT": "ALT",
    "ALAT": "ALT",
    "AST": "AST",
    "GOT": "AST",
    "ASAT": "AST",
    "GGT": "GGT",
    "GGT-2": "GGT",
    "ALP": "ALP",
    "ALKP": "ALP",
    "AMY": "Amylase",
    "AMYL": "Amylase",
    "AMYL2": "Amylase",
    "LIP": "Lipase",
    "LIPA": "Lipase",
    "LDH": "LDH",
    "LDHI2": "LDH",
    "CK": "CK",
    "CPK": "CK",
    "CK-MB": "CK-MB",
    "CKMB": "CK-MB",
    "CA": "Calcium",
    "CALC": "Calcium",
    "CA2": "Calcium",
    "MG": "Magnesium",
    "MAG": "Magnesium",
    "MG2": "Magnesium",
    "PHOS": "Phosphorus",
    "PHOS2": "Phosphorus",
    "IP": "Phosphorus",
    "FE": "Iron",
    "IRON": "Iron",
    "IRON2": "Iron",
    "NA": "Sodium",
    "K": "Potassium",
    "CL": "Chloride",
    "CRP": "CRP",
    "CRPLX": "CRP",
    "HS-CRP": "hs-CRP",
    "RF": "RF",
    "RF-II": "RF",
    "ASO": "ASO",
    "ASLO": "ASO",
    "HBA1C": "HbA1c",
    "A1C": "HbA1c",
    # Miễn dịch
    "TSH": "TSH",
    "FT3": "FT3",
    "FT4": "FT4",
    "T3": "T3",
    "T4": "T4",
    "AFP": "AFP",
    "CEA": "CEA",
    "CA125": "CA 125",
    "CA 125": "CA 125",
    "CA15-3": "CA 15-3",
    "CA 15-3": "CA 15-3",
    "CA19-9": "CA 19-9",
    "CA 19-9": "CA 19-9",
    "CA72-4": "CA 72-4",
    "CA 72-4": "CA 72-4",
    "PSA": "PSA",
    "TPSA": "Total PSA",
    "FPSA": "Free PSA",
    "FER": "Ferritin",
    "FERR": "Ferritin",
    "FERRITIN": "Ferritin",
    "BHCG": "β-hCG",
    "B-HCG": "β-hCG",
    "HCG": "β-hCG",
    "PCT": "Procalcitonin",
    "PROCALCITONIN": "Procalcitonin",
    "TNI": "Troponin I",
    "HS-TNI": "hs-Troponin I",
    "TNT": "Troponin T",
    "HS-TNT": "hs-Troponin T",
    "INS": "Insulin",
    "INSULIN": "Insulin",
    "CORT": "Cortisol",
    "CORTISOL": "Cortisol",
    "PRL": "Prolactin",
    "PROLACTIN": "Prolactin",
    "E2": "Estradiol",
    "PROG": "Progesterone",
    "TESTO": "Testosterone",
    "VIT D": "Vitamin D",
    "VITD": "Vitamin D",
    "25-OH VIT D": "Vitamin D",
    "VIT B12": "Vitamin B12",
    "VITB12": "Vitamin B12",
    "B12": "Vitamin B12",
    "FOL": "Folate",
    "FOLATE": "Folate",
    # Đông máu
    "PT": "PT",
    "INR": "INR",
    "APTT": "APTT",
    "FIB": "Fibrinogen",
    "FIBRINOGEN": "Fibrinogen",
    "D-DIMER": "D-Dimer",
    "DDIMER": "D-Dimer",
}


def format_common_analyte_name(test_code: str, test_full_name: str = "") -> str:
    """
    Chuyển mã viết tắt / ký hiệu ngoại kiểm (VD: RBC-Opt, PLT-Opt, Hb, PROT, GLU...)
    thành tên xét nghiệm thông dụng để in lên biểu mẫu Word.
    """
    raw_code = str(test_code or "").strip()
    if not raw_code:
        return str(test_full_name or "").strip()

    code_upper = raw_code.upper()
    if code_upper in COMMON_ANALYTE_DISPLAY_NAMES:
        return COMMON_ANALYTE_DISPLAY_NAMES[code_upper]

    # Loại bỏ hậu tố phương pháp thường gặp trong file ngoại kiểm (-Opt, -Imp, -O, -I, -F)
    stripped = re.sub(r"[-_\s]+(OPT|IMP|OPTICAL|IMPEDANCE)$", "", raw_code, flags=re.IGNORECASE).strip()
    if stripped.upper() in COMMON_ANALYTE_DISPLAY_NAMES:
        return COMMON_ANALYTE_DISPLAY_NAMES[stripped.upper()]

    # Nếu hậu tố đã bị gỡ khác với chuỗi gốc (VD: XYZ-Opt -> XYZ), ưu tiên chuỗi sạch
    if stripped and stripped.lower() != raw_code.lower():
        return stripped

    return raw_code


def find_default_template_path() -> Optional[str]:
    """Tìm file Word mẫu trắng mặc định trong thư mục dự án."""
    for path in DEFAULT_TEMPLATE_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def _sanitize_filename(text: str) -> str:
    s = str(text or "").strip()
    for ch in ("\\", "/", ":", "*", "?", '"', "<", ">", "|"):
        s = s.replace(ch, "-")
    return " ".join(s.split())


def infer_specialty_group(
    instrument_name: str,
    test_code: str,
    eqa_program_lookup: Optional[Dict[Tuple[str, str], str]] = None,
    eqa_inst_program_lookup: Optional[Dict[str, str]] = None,
) -> str:
    """
    Tự động phân loại nhóm xét nghiệm (Sinh hóa / Miễn dịch / HbA1c / Huyết học / Đông máu)
    dựa trên thông tin chương trình EQA, tên thiết bị và mã xét nghiệm.
    """
    inst_l = str(instrument_name or "").strip().lower()
    test_u = str(test_code or "").strip().upper()

    # 1. Ưu tiên kiểm tra theo chương trình EQA (program_name / program_code)
    prog_text = ""
    if eqa_program_lookup:
        prog_text = eqa_program_lookup.get((inst_l, test_u), "")
    if not prog_text and eqa_inst_program_lookup:
        prog_text = eqa_inst_program_lookup.get(inst_l, "")

    prog_l = str(prog_text or "").lower()
    if any(k in prog_l for k in ("miễn dịch", "mien dich", "immuno", "nội tiết", "noi tiet", "tumor")):
        return "Miễn dịch"
    if any(k in prog_l for k in ("hba1c", "a1c")):
        return "HbA1c"
    if any(k in prog_l for k in ("huyết học", "huyet hoc", "hemato", "huyết đồ")):
        return "Huyết học"
    if any(k in prog_l for k in ("đông máu", "dong mau", "coag")):
        return "Đông máu"

    # 2. Kiểm tra theo mã xét nghiệm đặc thù
    if "HBA1C" in test_u or test_u == "A1C":
        return "HbA1c"
    if test_u in IMMUNO_ANALYTE_KEYWORDS:
        return "Miễn dịch"
    if test_u in HEME_ANALYTE_KEYWORDS:
        return "Huyết học"
    if test_u in COAG_ANALYTE_KEYWORDS:
        return "Đông máu"

    # 3. Kiểm tra theo tên thiết bị
    if any(k in inst_l for k in ("alinity i", "architect i", "cobas e", "e411", "e601", "e801", "access", "advia centaur", "immulite", "vidas", "maglumi")):
        return "Miễn dịch"
    if any(k in inst_l for k in ("g11", "g8", "d-10", "d10", "hba1c", "a1c", "variant")):
        return "HbA1c"
    if any(k in inst_l for k in ("sysmex", "xn-", "xs-", "dxh", "mindray bc", "cell-dyn", "advia 2120")):
        return "Huyết học"
    if any(k in inst_l for k in ("acl", "cs-", "ca-", "stago", "coag")):
        return "Đông máu"

    if any(k in prog_l for k in ("sinh hóa", "sinh hoa", "biochem", "bc20")):
        return "Sinh hóa"

    return "Sinh hóa"


def default_qc_level_labels(instrument_name: str, level_nos: List[int]) -> List[str]:
    """
    Gợi ý nhãn cột 'Loại QC - Mức' theo thiết bị:
    - Ví dụ: Alinity i thường chạy mức 2, 3 (khi có 2 mức lưu là 1, 2 trong DB).
    - Cobas và các máy khác mặc định lấy đúng theo số mức (1, 2 hoặc 1, 2, 3).
    """
    inst_l = str(instrument_name or "").strip().lower()
    clean_nos = [int(x) for x in level_nos]
    if "alinity i" in inst_l and clean_nos == [1, 2]:
        return ["2", "3"]
    return [str(x) for x in clean_nos]


def parse_qc_level_labels_str(labels_str: str, expected_count: int, fallback_nos: List[int]) -> List[str]:
    """Chuyển chuỗi nhãn mức QC (ví dụ '2, 3' hoặc '1 / 2') thành danh sách khớp số lượng mức."""
    raw = str(labels_str or "").strip()
    if raw:
        parts = [p.strip() for p in re.split(r"[,;/\-|]+", raw) if p.strip()]
        if len(parts) == expected_count:
            return parts
    return [str(x) for x in fallback_nos]


def round_sigma_int(sigma_val: Any, cap_at_6: bool = True) -> int:
    """Làm tròn điểm Sigma sang số nguyên (HALF_UP), tùy chọn giới hạn trần 6σ."""
    try:
        dec = Decimal(str(float(sigma_val))).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
        val_int = int(dec)
    except Exception:
        val_int = 0
    if cap_at_6 and val_int > 6:
        return 6
    return val_int


def _fmt_number_clean(val: Any, max_decimals: int = 3) -> str:
    """Định dạng số đẹp như mẫu Word (bỏ số 0 thừa ở cuối phần thập phân)."""
    if val is None or pd.isna(val):
        return ""
    try:
        f = float(val)
    except (ValueError, TypeError):
        return str(val)
    s = f"{f:.{max_decimals}f}".rstrip("0").rstrip(".")
    return s if s else "0"


# ==============================================================================
# CÁC HÀM XỬ LÝ XML CỦA PYTHON-DOCX (GỘP Ô, VIỀN, FONT, SUBSCRIPT, IN ẤN)
# ==============================================================================
def _set_cell_borders(cell, color: str = "000000", sz: str = "4"):
    tcPr = cell._tc.get_or_add_tcPr()
    tcBorders = tcPr.find(qn("w:tcBorders"))
    if tcBorders is None:
        tcBorders = OxmlElement("w:tcBorders")
        tcPr.append(tcBorders)
    for edge in ("top", "left", "bottom", "right"):
        el = tcBorders.find(qn(f"w:{edge}"))
        if el is None:
            el = OxmlElement(f"w:{edge}")
            tcBorders.append(el)
        el.set(qn("w:val"), "single")
        el.set(qn("w:sz"), sz)
        el.set(qn("w:space"), "0")
        el.set(qn("w:color"), color)


def _set_cell_width_dxa(cell, width_dxa: int):
    tcPr = cell._tc.get_or_add_tcPr()
    tcW = tcPr.find(qn("w:tcW"))
    if tcW is None:
        tcW = OxmlElement("w:tcW")
        tcPr.append(tcW)
    tcW.set(qn("w:w"), str(width_dxa))
    tcW.set(qn("w:type"), "dxa")


def _set_row_cant_split(row):
    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:cantSplit")) is None:
        trPr.append(OxmlElement("w:cantSplit"))


def _set_row_tbl_header(row):
    trPr = row._tr.get_or_add_trPr()
    if trPr.find(qn("w:tblHeader")) is None:
        trPr.append(OxmlElement("w:tblHeader"))


def _set_row_min_height(row, height_twips: int = 440):
    trPr = row._tr.get_or_add_trPr()
    trHeight = trPr.find(qn("w:trHeight"))
    if trHeight is None:
        trHeight = OxmlElement("w:trHeight")
        trPr.append(trHeight)
    trHeight.set(qn("w:val"), str(height_twips))
    trHeight.set(qn("w:hRule"), "atLeast")


def _clear_cell_paragraphs(cell):
    """Xóa toàn bộ nội dung cũ trong ô, giữ lại 1 paragraph trống duy nhất."""
    for p in list(cell.paragraphs)[1:]:
        p._element.getparent().remove(p._element)
    p0 = cell.paragraphs[0]
    p0.text = ""
    p0.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p0.paragraph_format.space_before = Pt(2)
    p0.paragraph_format.space_after = Pt(2)
    p0.paragraph_format.line_spacing = 1.15
    cell.vertical_alignment = WD_ALIGN_VERTICAL.CENTER
    return p0


def _add_styled_run(
    paragraph,
    text: str,
    font_name: str = "Times New Roman",
    font_size: float = 12.0,
    bold: bool = False,
    subscript: bool = False,
):
    run = paragraph.add_run(text)
    run.font.name = font_name
    run.font.size = Pt(font_size)
    run.bold = bold
    run.font.subscript = subscript
    rPr = run._r.get_or_add_rPr()
    rFonts = rPr.find(qn("w:rFonts"))
    if rFonts is None:
        rFonts = OxmlElement("w:rFonts")
        rPr.insert(0, rFonts)
    rFonts.set(qn("w:ascii"), font_name)
    rFonts.set(qn("w:hAnsi"), font_name)
    rFonts.set(qn("w:cs"), font_name)
    return run


def _write_plain_cell(cell, text: str, font_size: float = 12.0, bold: bool = False):
    p = _clear_cell_paragraphs(cell)
    lines = str(text or "").split("\n")
    for idx, line in enumerate(lines):
        if idx > 0:
            p = cell.add_paragraph()
            p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p.paragraph_format.space_before = Pt(2)
            p.paragraph_format.space_after = Pt(2)
            p.paragraph_format.line_spacing = 1.15
        _add_styled_run(p, line, font_size=font_size, bold=bold)


def _append_westgard_rule_runs(paragraph, rule_tokens: List[Tuple[str, str]], font_size: float = 12.0):
    """
    Ghi chuỗi luật Westgard với chỉ số dưới (subscript) chuẩn:
    Ví dụ: [('1', '3s'), ('2', '2S'), ('R', '4S'), ('4', '1S'), ('10', 'X')]
    -> 1₃ₛ/2₂ₛ/R₄ₛ/4₁ₛ/10ₓ
    """
    for idx, (main_txt, sub_txt) in enumerate(rule_tokens):
        if idx > 0:
            _add_styled_run(paragraph, "/", font_size=font_size)
        _add_styled_run(paragraph, main_txt, font_size=font_size)
        if sub_txt:
            _add_styled_run(paragraph, sub_txt, font_size=font_size, subscript=True)


def _write_westgard_high_sigma_cell(cell, sigma_int: int, num_levels: int):
    """Ghi luật Westgard cho mức Sigma >= 5 (1_3s hoặc 1_3s/2_2S/R_4S)."""
    p = _clear_cell_paragraphs(cell)
    if sigma_int >= 6:
        tokens = [("1", "3s")]
    else:
        if num_levels == 3:
            tokens = [("1", "3s"), ("2of3", "2S"), ("R", "4S")]
        else:
            tokens = [("1", "3s"), ("2", "2S"), ("R", "4S")]
    _append_westgard_rule_runs(p, tokens, font_size=12.0)


def _write_westgard_classic_cell(cell):
    """
    Ghi bộ quy tắc Westgard cổ điển (khi Sigma < 5) vào ô đã gộp cột 10 & 11:
        Áp dụng bộ quy tắc Westgard:
        1₃ₛ/2₂ₛ/R₄ₛ/4₁ₛ/10ₓ
    """
    p1 = _clear_cell_paragraphs(cell)
    _add_styled_run(p1, "Áp dụng bộ quy tắc Westgard:", font_size=12.0)

    p2 = cell.add_paragraph()
    p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
    p2.paragraph_format.space_before = Pt(2)
    p2.paragraph_format.space_after = Pt(2)
    p2.paragraph_format.line_spacing = 1.15
    classic_tokens = [("1", "3s"), ("2", "2S"), ("R", "4S"), ("4", "1S"), ("10", "X")]
    _append_westgard_rule_runs(p2, classic_tokens, font_size=12.0)


def _update_header_metadata(doc: Document, issue_no: str = "", effective_date: str = ""):
    """Cập nhật Lần ban hành và Ngày hiệu lực trong Header Table của biểu mẫu ISO."""
    for section in doc.sections:
        header = section.header
        if not header or not header.tables:
            continue
        htbl = header.tables[0]
        for row in htbl.rows:
            cells_text = [c.text.strip() for c in row.cells]
            if len(row.cells) >= 4:
                if issue_no and any("Lần ban hành" in t for t in cells_text):
                    _replace_cell_text_keep_style(row.cells[3], issue_no.strip())
                if effective_date and any("Ngày hiệu lực" in t for t in cells_text):
                    _replace_cell_text_keep_style(row.cells[3], effective_date.strip())


def _replace_cell_text_keep_style(cell, new_text: str):
    """Thay chữ trong ô Header nhưng giữ nguyên font/size/màu/căn lề gốc."""
    if not cell.paragraphs:
        cell.text = new_text
        return
    p = cell.paragraphs[0]
    if p.runs:
        p.runs[0].text = new_text
        for r in p.runs[1:]:
            r.text = ""
    else:
        p.text = new_text


def _update_footer_sign_date(doc: Document, sign_date: Optional[date] = None):
    """Cập nhật dòng 'Cà Mau, ngày ... tháng ... năm ...' trong bảng chữ ký cuối trang và xóa dòng thừa."""
    if len(doc.tables) < 2:
        return
    sig_tbl = doc.tables[1]

    for r_idx in range(len(sig_tbl.rows) - 1, 0, -1):
        row = sig_tbl.rows[r_idx]
        if not any(c.text.strip() for c in row.cells):
            sig_tbl._tbl.remove(row._tr)

    if sign_date is None:
        return

    date_line_new = f"Cà Mau, ngày {sign_date.day:02d} tháng {sign_date.month:02d} năm {sign_date.year}"
    for row in sig_tbl.rows:
        for cell in row.cells:
            for p in cell.paragraphs:
                if "Cà Mau" in p.text and "ngày" in p.text:
                    if p.runs:
                        leading_tabs = ""
                        m_tab = re.match(r"^(\s+)", p.text)
                        if m_tab:
                            leading_tabs = m_tab.group(1)
                        p.runs[0].text = f"{leading_tabs}{date_line_new}"
                        for r in p.runs[1:]:
                            r.text = ""
                    else:
                        p.text = date_line_new


def _remove_trailing_blank_paragraphs(doc: Document):
    """Loại bỏ các đoạn rỗng thừa sau bảng chữ ký để tránh sinh trang trắng cuối tài liệu."""
    body = doc.element.body
    children = list(body)
    for el in reversed(children):
        tag = el.tag.split("}")[-1]
        if tag == "sectPr":
            continue
        if tag == "p":
            txt = "".join(el.itertext()).strip()
            has_drawing = el.find(f".//{qn('w:drawing')}") is not None
            if not txt and not has_drawing:
                body.remove(el)
                continue
        break


# ==============================================================================
# HÀM CHÍNH: SINH FILE WORD CHO 1 CẶP (NHÓM XN × THIẾT BỊ)
# ==============================================================================
def build_word_filename(
    specialty: str,
    instrument_display: str,
    doc_date: Optional[date] = None,
    quarter_period: str = "",
) -> str:
    """
    Đặt tên file chuẩn theo mẫu của khoa:
    XN.QL.BM.035.04 BẢNG LỰA CHỌN LUẬT NỘI KIỂM MD ALINITY I 30.09.26.docx
    """
    short_dept = SPECIALTY_SHORT_CODE.get(specialty, "XN")
    inst_clean = _sanitize_filename(instrument_display).upper()
    if doc_date is not None:
        date_part = doc_date.strftime("%d.%m.%y")
    elif quarter_period:
        date_part = _sanitize_filename(quarter_period.replace("/", "."))
    else:
        date_part = datetime.now().strftime("%d.%m.%y")
    return f"XN.QL.BM.035.04 BẢNG LỰA CHỌN LUẬT NỘI KIỂM {short_dept} {inst_clean} {date_part}.docx"


def generate_westgard_word_bytes(
    df_group: pd.DataFrame,
    template_source: Union[str, bytes, io.BytesIO],
    instrument_display: str = "",
    qc_level_map: Optional[Dict[str, List[str]]] = None,
    analyte_name_map: Optional[Dict[str, str]] = None,
    issue_no: str = "",
    effective_date: str = "",
    sign_date: Optional[date] = None,
    cap_sigma_at_6: bool = True,
) -> bytes:
    """
    Xuất 1 file Word (.docx) hoàn chỉnh từ file mẫu trắng cho 1 nhóm (Nhóm XN × Thiết bị).
    - Tự động thêm dòng theo từng xét nghiệm và các mức QC của xét nghiệm đó.
    - Hiển thị tên xét nghiệm thông dụng (RBC-Opt -> RBC, Hb -> Hemoglobin, PROT -> Protein...).
    - Gộp ô dọc (STT, Tên thiết bị, Tên xét nghiệm, Luật áp dụng, Nguồn TEa).
    - Sigma làm tròn nguyên; nếu Sigma < 5 -> áp dụng bộ quy tắc Westgard cổ điển và gộp 2 cột cuối.
    """
    if isinstance(template_source, bytes):
        doc = Document(io.BytesIO(template_source))
    elif isinstance(template_source, io.BytesIO):
        template_source.seek(0)
        doc = Document(template_source)
    else:
        doc = Document(template_source)

    _update_header_metadata(doc, issue_no=issue_no, effective_date=effective_date)
    _update_footer_sign_date(doc, sign_date=sign_date)

    if not doc.tables:
        raise ValueError("File mẫu Word không có bảng dữ liệu.")

    table = doc.tables[0]
    header_row = table.rows[0]
    _set_row_tbl_header(header_row)
    _set_row_cant_split(header_row)

    col_widths_dxa: List[int] = []
    for cell in header_row.cells:
        tcPr = cell._tc.find(qn("w:tcPr"))
        tcW = tcPr.find(qn("w:tcW")) if tcPr is not None else None
        w_val = int(tcW.get(qn("w:w"))) if (tcW is not None and tcW.get(qn("w:w"))) else 1100
        col_widths_dxa.append(w_val)

    for r_idx in range(len(table.rows) - 1, 0, -1):
        table._tbl.remove(table.rows[r_idx]._tr)

    if df_group.empty:
        out_buf = io.BytesIO()
        doc.save(out_buf)
        return out_buf.getvalue()

    df_work = df_group.copy()
    df_work["level_no"] = pd.to_numeric(df_work["level_no"], errors="coerce").fillna(1).astype(int)
    df_work = df_work.sort_values(by=["test_code", "level_no"], ascending=[True, True]).reset_index(drop=True)

    grouped_analytes = list(df_work.groupby("test_code", sort=False))

    for stt, (test_code, grp) in enumerate(grouped_analytes, start=1):
        grp_sorted = grp.sort_values(by="level_no", ascending=True).reset_index(drop=True)
        n_lv = len(grp_sorted)
        inst_name_row = instrument_display.strip() or str(grp_sorted["instrument_name"].iloc[0]).strip()
        tea_source_str = str(grp_sorted["tea_source"].iloc[0] or "").strip()
        full_name_db = (
            str(grp_sorted["test_full_name"].iloc[0] or "").strip()
            if "test_full_name" in grp_sorted.columns
            else ""
        )

        # Lấy tên xét nghiệm thông dụng (ưu tiên tên người dùng đã chỉnh trong bảng preview)
        code_upper = str(test_code).strip().upper()
        if analyte_name_map and code_upper in analyte_name_map and str(analyte_name_map[code_upper]).strip():
            display_test_name = str(analyte_name_map[code_upper]).strip()
        else:
            display_test_name = format_common_analyte_name(str(test_code), full_name_db)

        level_nos = grp_sorted["level_no"].tolist()
        if qc_level_map and code_upper in qc_level_map:
            lv_labels = qc_level_map[code_upper]
            if len(lv_labels) != n_lv:
                lv_labels = default_qc_level_labels(inst_name_row, level_nos)
        else:
            lv_labels = default_qc_level_labels(inst_name_row, level_nos)

        sigma_ints = [
            round_sigma_int(grp_sorted["sigma_val"].iloc[i], cap_at_6=cap_sigma_at_6)
            for i in range(n_lv)
        ]
        all_below_5 = all(s < 5 for s in sigma_ints)

        created_rows = []
        for i in range(n_lv):
            new_row = table.add_row()
            _set_row_cant_split(new_row)
            _set_row_min_height(new_row, height_twips=460)
            for ci, w_dxa in enumerate(col_widths_dxa):
                if ci < len(new_row.cells):
                    _set_cell_width_dxa(new_row.cells[ci], w_dxa)
                    _set_cell_borders(new_row.cells[ci])
            created_rows.append(new_row)

        for i in range(n_lv):
            row_data = grp_sorted.iloc[i]
            w_row = created_rows[i]

            _write_plain_cell(w_row.cells[3], lv_labels[i])
            _write_plain_cell(w_row.cells[5], _fmt_number_clean(row_data.get("tea_pct"), max_decimals=2))
            _write_plain_cell(w_row.cells[7], _fmt_number_clean(row_data.get("cv_pct"), max_decimals=3))
            _write_plain_cell(w_row.cells[8], _fmt_number_clean(row_data.get("bias_pct"), max_decimals=3))
            _write_plain_cell(w_row.cells[9], str(sigma_ints[i]))

            if not all_below_5:
                if sigma_ints[i] >= 5:
                    n_qc_run = 3 if n_lv == 3 else 2
                    _write_plain_cell(w_row.cells[10], f"N = {n_qc_run}\nR = 1")
                    _write_westgard_high_sigma_cell(w_row.cells[11], sigma_ints[i], num_levels=n_lv)
                else:
                    merged_rule_cell = w_row.cells[10].merge(w_row.cells[11])
                    _write_westgard_classic_cell(merged_rule_cell)

        first_row = created_rows[0]
        last_row = created_rows[-1]
        merged_common_vals = {
            0: str(stt),
            1: inst_name_row,
            2: display_test_name,
            4: "Westgard\nSigma",
            6: tea_source_str,
        }
        for col_idx, text_val in merged_common_vals.items():
            target_cell = first_row.cells[col_idx]
            if n_lv > 1:
                target_cell = first_row.cells[col_idx].merge(last_row.cells[col_idx])
            _write_plain_cell(target_cell, text_val)

        if all_below_5:
            classic_cell = first_row.cells[10].merge(last_row.cells[11])
            _write_westgard_classic_cell(classic_cell)

    _remove_trailing_blank_paragraphs(doc)

    out_buf = io.BytesIO()
    doc.save(out_buf)
    return out_buf.getvalue()


def generate_batch_word_zip(
    groups_payload: List[Dict[str, Any]],
    template_source: Union[str, bytes, io.BytesIO],
    issue_no: str = "",
    effective_date: str = "",
    sign_date: Optional[date] = None,
    quarter_period: str = "",
    cap_sigma_at_6: bool = True,
) -> bytes:
    """
    Đóng gói toàn bộ các file Word (đã tách riêng theo từng Nhóm XN × Thiết bị) vào 1 file .zip.
    """
    zip_buf = io.BytesIO()
    used_names = set()

    with zipfile.ZipFile(zip_buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        for grp in groups_payload:
            specialty = grp["specialty"]
            inst_display = grp["instrument_display"]
            df_sub = grp["df"]
            qc_level_map = grp.get("qc_level_map", {})
            analyte_name_map = grp.get("analyte_name_map", {})

            docx_bytes = generate_westgard_word_bytes(
                df_group=df_sub,
                template_source=template_source,
                instrument_display=inst_display,
                qc_level_map=qc_level_map,
                analyte_name_map=analyte_name_map,
                issue_no=issue_no,
                effective_date=effective_date,
                sign_date=sign_date,
                cap_sigma_at_6=cap_sigma_at_6,
            )

            fname = build_word_filename(
                specialty=specialty,
                instrument_display=inst_display,
                doc_date=sign_date,
                quarter_period=quarter_period,
            )
            if fname in used_names:
                stem, ext = os.path.splitext(fname)
                idx = 2
                while f"{stem}_{idx}{ext}" in used_names:
                    idx += 1
                fname = f"{stem}_{idx}{ext}"
            used_names.add(fname)

            zf.writestr(fname, docx_bytes)

    return zip_buf.getvalue()