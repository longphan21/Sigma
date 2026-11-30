import io
import json
import math
import re
from datetime import datetime, date
from typing import List, Dict, Any, Tuple, Optional
import pandas as pd
import streamlit as st
from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
from openpyxl.utils import get_column_letter

from ui_theme import (
    render_page_banner,
    render_html,
    queue_popup,
    format_status_badge_html,
    persistent_selectbox,
    render_step_lock_header,
)
from database import (
    get_all_results_joined,
    get_all_iqc_lots,
    save_iqc_lot,
    delete_iqc_lot,
    get_all_cv_summaries,
    save_cv_summary_records,
    delete_cv_summary_by_test,
    parse_ym_tuple,
)

QUARTER_OPTIONS: List[Tuple[int, str, int]] = [
    (1, "Q1 (Mar)", 3),
    (2, "Q2 (Jun)", 6),
    (3, "Q3 (Sep)", 9),
    (4, "Q4 (Dec)", 12),
]

HEMATOLOGY_NULL_DEFAULT_TESTS = {
    "HB", "HGB", "RBC", "RBC-OPT", "RBC-IMP",
    "WBC", "WBC-OPT", "WBC-IMP",
    "PLT", "PLT-OPT", "PLT-IMP",
    "HCT", "MCV", "MCH", "MCHC", "RDW", "MPV",
}

MIN_PICK_DATE = date(2020, 1, 1)
MAX_PICK_DATE = date(2035, 12, 31)

SEG_COL_NAME = "Đợt set range"
SEG_COL_SD = "SD"
SEG_COL_N = "n"


def _sanitize_filename_part(text: str) -> str:
    s = str(text or "").strip()
    for ch in ("\\", "/", ":", "*", "?", '"', "<", ">", "|"):
        s = s.replace(ch, "-")
    return " ".join(s.split())


def _build_excel_filename(
    df_q: pd.DataFrame,
    quarter_code: str,
    selected_inst: str = "All Instruments",
    suffix: str = "",
) -> str:
    """Tạo tên file Excel theo định dạng: Dòng máy - Đợt X-YYYY.xlsx"""
    if selected_inst and selected_inst != "All Instruments":
        inst_part = selected_inst
    elif not df_q.empty and "instrument_name" in df_q.columns:
        unique_insts = [
            str(x).strip()
            for x in df_q["instrument_name"].dropna().unique().tolist()
            if str(x).strip()
        ]
        inst_part = unique_insts[0] if len(unique_insts) == 1 else "Tất cả dòng máy"
    else:
        inst_part = "Tất cả dòng máy"

    q_str = str(quarter_code or "").strip()
    m_q = re.match(r"^Q([1-4])/(\d{4})$", q_str, re.IGNORECASE)
    if m_q:
        period_part = f"Đợt {m_q.group(1)}-{m_q.group(2)}"
    elif q_str.startswith("All_"):
        yr_part = q_str.replace("All_", "").strip()
        period_part = f"Đợt 1-4-{yr_part}"
    else:
        period_part = q_str.replace("/", "-")

    base = f"{_sanitize_filename_part(inst_part)} - {_sanitize_filename_part(period_part)}"
    if suffix:
        base = f"{base} - {suffix}"
    return f"{base}.xlsx"


def _format_lot_period(start_d: Any, end_d: Any) -> str:
    s = str(start_d or "").strip()
    e = str(end_d or "").strip()
    if s and e:
        return f"{s} – {e}"
    return s or e or "-"


def _format_analyte_heading(test_code: str, full_name: str) -> str:
    """Tránh lặp tên dạng Chloride (Chloride (Chloride)) trên tiêu đề Bước 2."""
    c = str(test_code or "").strip()
    f = str(full_name or "").strip()
    if not f or f.lower() == c.lower():
        return f"**{c}**"
    if f.lower().startswith(f"{c.lower()} ({c.lower()}"):
        return f"**{c}**"
    return f"**{c}** ({f})"


def _parse_date_safe(val: Any, fallback: date) -> date:
    """Chuyển chuỗi ngày (DD/MM/YYYY, MM/YYYY, YYYY-MM-DD) sang đối tượng date an toàn cho lịch."""
    if isinstance(val, datetime):
        d = val.date()
    elif isinstance(val, date):
        d = val
    else:
        s = str(val or "").strip()
        d = None
        for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y", "%Y/%m/%d", "%m/%Y"):
            try:
                parsed = datetime.strptime(s, fmt)
                d = date(parsed.year, parsed.month, 1) if fmt == "%m/%Y" else parsed.date()
                break
            except ValueError:
                continue
        if d is None:
            d = fallback

    if d < MIN_PICK_DATE:
        return MIN_PICK_DATE
    if d > MAX_PICK_DATE:
        return MAX_PICK_DATE
    return d


def _is_valid_pos_num(val: Any) -> bool:
    if val is None or pd.isna(val):
        return False
    try:
        return float(val) > 0
    except (ValueError, TypeError):
        return False


# ==============================================================================
# HÀM HỖ TRỢ TÍNH SD POOLED CHO 1 LOT QC (NHIỀU ĐỢT SET RANGE — CLSI C24-A4)
# ==============================================================================
def _make_segments_df(rows: List[Dict[str, Any]]) -> pd.DataFrame:
    if not rows:
        rows = [{SEG_COL_NAME: "Đợt 1", SEG_COL_SD: 2.0, SEG_COL_N: 20.0}]
    df = pd.DataFrame({
        SEG_COL_NAME: pd.Series([str(r.get(SEG_COL_NAME, f"Đợt {i + 1}")) for i, r in enumerate(rows)], dtype="object"),
        SEG_COL_SD: pd.Series([r.get(SEG_COL_SD, float("nan")) for r in rows], dtype="float64"),
        SEG_COL_N: pd.Series([r.get(SEG_COL_N, float("nan")) for r in rows], dtype="float64"),
    })
    return df


def _parse_sd_segments_to_df(
    raw_segments: Any,
    fallback_sd: Any = None,
    fallback_n: Any = None,
) -> pd.DataFrame:
    """Đọc danh sách đợt set range từ JSON (tương thích ngược với các lô cũ chỉ có 1 cặp SD, n)."""
    parsed_rows: List[Dict[str, Any]] = []
    raw_str = str(raw_segments or "").strip()
    if raw_str:
        try:
            loaded = json.loads(raw_str)
            if isinstance(loaded, list):
                for idx, item in enumerate(loaded):
                    if isinstance(item, dict):
                        lbl = str(item.get("range", "") or "").strip() or f"Đợt {idx + 1}"
                        sd_v = float(item["sd"]) if _is_valid_pos_num(item.get("sd")) else float("nan")
                        n_v = float(int(round(float(item["n"])))) if _is_valid_pos_num(item.get("n")) else float("nan")
                        parsed_rows.append({SEG_COL_NAME: lbl, SEG_COL_SD: sd_v, SEG_COL_N: n_v})
        except (ValueError, TypeError, json.JSONDecodeError):
            parsed_rows = []

    if not parsed_rows and _is_valid_pos_num(fallback_sd) and _is_valid_pos_num(fallback_n):
        parsed_rows = [{
            SEG_COL_NAME: "Đợt 1",
            SEG_COL_SD: float(fallback_sd),
            SEG_COL_N: float(int(round(float(fallback_n)))),
        }]

    return _make_segments_df(parsed_rows)


def _count_lot_segments(raw_segments: Any) -> int:
    raw_str = str(raw_segments or "").strip()
    if not raw_str:
        return 1
    try:
        loaded = json.loads(raw_str)
        if isinstance(loaded, list) and len(loaded) > 0:
            return len(loaded)
    except Exception:
        pass
    return 1


def _calc_sd_pooled_from_segments(df_seg: pd.DataFrame) -> Dict[str, Any]:
    """
    Tính SD pooled trong 1 lô QC qua k đợt set range (CLSI C24-A4 trang 29):
        SD_pooled = sqrt( sum((n_i - 1) * SD_i^2) / (sum(n_i) - k) )
    - Nếu lô không set range (k = 1): tự rút gọn về SD_pooled = SD_1 và Total N = n_1.
    - Bỏ qua các dòng trống; cảnh báo nếu có dòng SD > 0 nhưng n <= 1.
    """
    valid_segments: List[Dict[str, Any]] = []
    invalid_n_rows: List[str] = []

    if isinstance(df_seg, pd.DataFrame) and not df_seg.empty:
        for idx, row in df_seg.iterrows():
            label = str(row.get(SEG_COL_NAME, "") or "").strip() or f"Đợt {idx + 1}"
            sd_raw = row.get(SEG_COL_SD)
            n_raw = row.get(SEG_COL_N)

            if pd.isna(sd_raw) and pd.isna(n_raw):
                continue

            try:
                sd_f = float(sd_raw) if pd.notna(sd_raw) else 0.0
                n_i = int(round(float(n_raw))) if pd.notna(n_raw) else 0
            except (ValueError, TypeError):
                continue

            if sd_f > 0 and n_i > 1:
                valid_segments.append({"range": label, "sd": sd_f, "n": n_i})
            elif sd_f > 0 and n_i <= 1:
                invalid_n_rows.append(label)

    k = len(valid_segments)
    if k == 0:
        return {
            "has_valid": False,
            "k": 0,
            "total_n": 0,
            "df_total": 0,
            "sd_pooled_raw": 0.0,
            "sd_pooled_4dec": 0.0,
            "valid_segments": [],
            "invalid_n_rows": invalid_n_rows,
            "formula_detail": "-",
        }

    total_n = sum(s["n"] for s in valid_segments)
    df_total = total_n - k
    num_sum = sum((s["n"] - 1) * (s["sd"] ** 2) for s in valid_segments)
    sd_raw_val = math.sqrt(num_sum / df_total) if df_total > 0 else 0.0
    sd_4dec = round(sd_raw_val, 4)

    if k == 1:
        formula_str = f"SD tích lũy = {sd_4dec:.4f} (1 đợt, n = {total_n})"
    else:
        terms = " + ".join([f"({s['n']}-1)×{s['sd']:.4f}²" for s in valid_segments])
        formula_str = f"√[({terms}) / ({total_n} - {k})] = {sd_4dec:.4f}"

    return {
        "has_valid": True,
        "k": k,
        "total_n": total_n,
        "df_total": df_total,
        "sd_pooled_raw": sd_raw_val,
        "sd_pooled_4dec": sd_4dec,
        "valid_segments": valid_segments,
        "invalid_n_rows": invalid_n_rows,
        "formula_detail": formula_str,
    }


def _style_cv_worksheet(ws, df_sheet: pd.DataFrame):
    """Định dạng bảng Excel cho báo cáo CV% tích lũy."""
    header_fill = PatternFill(start_color="1B5E20", end_color="1B5E20", fill_type="solid")
    zebra_fill = PatternFill(start_color="F4FAF6", end_color="F4FAF6", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    body_font = Font(name="Calibri", size=10, color="0A2540")
    thin_side = Side(style="thin", color="D0D7DE")
    border = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)

    n_cols = len(df_sheet.columns)
    n_rows = len(df_sheet) + 1

    ws.freeze_panes = "A2"
    ws.row_dimensions[1].height = 24
    if n_cols > 0:
        ws.auto_filter.ref = f"A1:{get_column_letter(n_cols)}{max(n_rows, 1)}"

    col_names = list(df_sheet.columns)
    for c_idx in range(1, n_cols + 1):
        cell = ws.cell(row=1, column=c_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = border

    for r_idx in range(2, n_rows + 1):
        ws.row_dimensions[r_idx].height = 20
        is_zebra = (r_idx % 2 == 1)
        for c_idx in range(1, n_cols + 1):
            cell = ws.cell(row=r_idx, column=c_idx)
            col_name = col_names[c_idx - 1]
            cell.font = body_font
            cell.border = border
            if is_zebra:
                cell.fill = zebra_fill

            if col_name in ("Pooled Mean", "Cumulative CV %"):
                cell.alignment = Alignment(horizontal="right", vertical="center")
                if cell.value is not None and cell.value != "":
                    cell.number_format = "0.000"
            elif col_name in ("Lots", "Total Points (N)"):
                cell.alignment = Alignment(horizontal="center", vertical="center")
                if cell.value is not None and cell.value != "":
                    cell.number_format = "0"
            elif col_name in ("Quarter", "Analyte", "Unit"):
                cell.alignment = Alignment(horizontal="center", vertical="center")
            else:
                cell.alignment = Alignment(horizontal="left", vertical="center")

    for c_idx, col_name in enumerate(col_names, start=1):
        max_len = len(str(col_name))
        if not df_sheet.empty:
            for val in df_sheet[col_name]:
                if pd.notna(val):
                    max_len = max(max_len, len(str(val)))
        ws.column_dimensions[get_column_letter(c_idx)].width = min(max(max_len + 4, 11), 42)


def _calc_pooled_cv(df_sub: pd.DataFrame) -> Dict[str, Any]:
    """
    Tính CV cộng dồn giữa các lô QC đã chọn:
    - Nếu các Lot đều có số điểm n > 0: CV_cộng_dồn = Σ(CV_i * n_i) / Σ(n_i)
    - Nếu Lot thuộc nhóm Huyết học (Mean, SD, n = Null): lấy trực tiếp CV% (1 lot) hoặc trung bình cộng CV% (nhiều lot).
    """
    if df_sub.empty:
        return {
            "n_lots": 0,
            "total_points": 0,
            "pooled_cv_3dec": 0.0,
            "pooled_mean_3dec": None,
            "lots_str": "-",
            "formula_detail": "-",
        }

    valid = df_sub.dropna(subset=["cv_pct"]).copy()
    valid = valid[valid["cv_pct"] > 0]
    if valid.empty:
        return {
            "n_lots": 0,
            "total_points": 0,
            "pooled_cv_3dec": 0.0,
            "pooled_mean_3dec": None,
            "lots_str": "-",
            "formula_detail": "-",
        }

    cv_vals = valid["cv_pct"].astype(float).tolist()
    n_raw_list = valid["n_points"].tolist()
    mean_raw_list = valid["mean_val"].tolist()

    lot_with_period = []
    for _, r in valid.iterrows():
        l_no = str(r.get("lot_no", "")).strip()
        p_str = _format_lot_period(r.get("start_date", ""), r.get("cutoff_date", ""))
        lot_with_period.append(f"{l_no} ({p_str})" if p_str != "-" else l_no)

    all_have_n = all(_is_valid_pos_num(n_v) for n_v in n_raw_list)

    if all_have_n:
        n_vals = [int(float(n_v)) for n_v in n_raw_list]
        total_n: Optional[int] = sum(n_vals)
        weighted_cv_sum = sum(c * n for c, n in zip(cv_vals, n_vals))
        pooled_cv = round(weighted_cv_sum / total_n, 3) if total_n and total_n > 0 else 0.0

        valid_means = [(float(m), n) for m, n in zip(mean_raw_list, n_vals) if _is_valid_pos_num(m)]
        if valid_means:
            m_sum = sum(m * n for m, n in valid_means)
            n_m_sum = sum(n for _, n in valid_means)
            pooled_mean: Optional[float] = round(m_sum / n_m_sum, 3) if n_m_sum > 0 else None
        else:
            pooled_mean = None

        if len(cv_vals) == 1:
            formula_str = f"{cv_vals[0]:.3f}% (n={n_vals[0]})"
        else:
            num_terms = " + ".join([f"({c:.3f}% × {n})" for c, n in zip(cv_vals, n_vals)])
            den_terms = " + ".join([str(n) for n in n_vals])
            formula_str = f"[{num_terms}] / ({den_terms}) = {pooled_cv:.3f}%"
    else:
        total_n = None
        pooled_cv = round(sum(cv_vals) / len(cv_vals), 3)
        valid_m_only = [float(m) for m in mean_raw_list if _is_valid_pos_num(m)]
        pooled_mean = round(sum(valid_m_only) / len(valid_m_only), 3) if valid_m_only else None

        if len(cv_vals) == 1:
            formula_str = f"{cv_vals[0]:.3f}% (Mean/SD/n = Null)"
        else:
            terms = " + ".join([f"{c:.3f}%" for c in cv_vals])
            formula_str = f"({terms}) / {len(cv_vals)} = {pooled_cv:.3f}% (n = Null)"

    return {
        "n_lots": len(valid),
        "total_points": total_n,
        "pooled_cv_3dec": pooled_cv,
        "pooled_mean_3dec": pooled_mean,
        "lots_str": ", ".join(lot_with_period),
        "formula_detail": formula_str,
    }


def _render_cv_quarter_summary_table(
    df_q: pd.DataFrame,
    quarter_code: str,
    key_suffix: str,
    selected_inst: str = "All Instruments",
):
    if df_q.empty:
        render_html(f'<div class="search-result-pill">No saved CV% records for <b>{quarter_code}</b>.</div>')
        return

    df_show = df_q[[
        "quarter_period", "instrument_name", "test_code", "unit", "level_name",
        "pooled_mean", "n_lots", "selected_lots", "total_points", "chosen_cv_pct", "updated_at"
    ]].copy()
    df_show["pooled_mean"] = pd.to_numeric(df_show["pooled_mean"], errors="coerce").round(3)
    df_show["total_points"] = pd.to_numeric(df_show["total_points"], errors="coerce")
    df_show["chosen_cv_pct"] = pd.to_numeric(df_show["chosen_cv_pct"], errors="coerce").round(3)

    df_display = df_show.rename(columns={
        "quarter_period": "Quarter",
        "instrument_name": "Instrument",
        "test_code": "Analyte",
        "unit": "Unit",
        "level_name": "Level",
        "pooled_mean": "Pooled Mean",
        "n_lots": "Lots",
        "selected_lots": "Selected Lots (From – To)",
        "total_points": "Total Points (N)",
        "chosen_cv_pct": "Cumulative CV %",
        "updated_at": "Updated",
    })

    st.dataframe(
        df_display,
        column_config={
            "Pooled Mean": st.column_config.NumberColumn("Pooled Mean", format="%.3f"),
            "Total Points (N)": st.column_config.NumberColumn("Total Points (N)", format="%d"),
            "Cumulative CV %": st.column_config.NumberColumn("Cumulative CV %", format="%.3f%%"),
        },
        use_container_width=True,
        hide_index=True,
        key=f"df_cv_saved_table_{key_suffix}",
    )

    act_c1, act_c2, act_c3 = st.columns([1.2, 2.2, 1.2], vertical_alignment="bottom")
    excel_buf = io.BytesIO()
    with pd.ExcelWriter(excel_buf, engine="openpyxl") as writer:
        df_display.to_excel(writer, index=False, sheet_name="CV_Summary")
        _style_cv_worksheet(writer.sheets["CV_Summary"], df_display)
    export_fname = _build_excel_filename(df_q, quarter_code, selected_inst=selected_inst, suffix="CV")

    act_c1.download_button(
        f":material/table_view: Export Excel ({quarter_code})",
        data=excel_buf.getvalue(),
        file_name=export_fname,
        mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        use_container_width=True,
        key=f"dl_cv_btn_{key_suffix}",
    )

    saved_items = [
        f"{r['quarter_period']} | {r['instrument_name']} | {r['test_code']}"
        for _, r in df_q[["quarter_period", "instrument_name", "test_code"]].drop_duplicates().iterrows()
    ]
    del_item = act_c2.selectbox(
        "Record to delete",
        saved_items,
        label_visibility="collapsed",
        key=f"del_cv_sel_{key_suffix}",
    )
    if act_c3.button(
        ":material/delete: Delete Record",
        type="secondary",
        use_container_width=True,
        key=f"del_cv_btn_{key_suffix}",
    ):
        p_q, p_inst, p_test = [x.strip() for x in del_item.split("|", 2)]
        delete_cv_summary_by_test(p_test, instrument_name=p_inst, quarter_period=p_q)
        queue_popup("Deleted", f"Removed CV% summary of {p_test} ({p_inst}) from {p_q}.", "error")
        st.rerun()


def render_cv_manager_page():
    render_page_banner("IQC Lot & Cumulative CV% Manager")

    df_eqa = get_all_results_joined()
    df_lots = get_all_iqc_lots()
    df_saved_all = get_all_cv_summaries()

    if df_eqa.empty and df_lots.empty:
        with st.container(border=True):
            st.markdown("#### :material/info: No Instrument / Analyte Data Available")
            st.write("Please upload a VEQAS PDF report in **1. Bias Calculator → Import PDF** first.")
        return

    ym_parsed = (
        [parse_ym_tuple(m) for m in df_eqa["month_year"].dropna().unique().tolist()]
        if not df_eqa.empty
        else []
    )
    years_in_db = sorted(list({yr for yr, _ in ym_parsed if yr > 2000} | {datetime.now().year, 2026}), reverse=True)

    tab_calc, tab_saved = st.tabs([
        "🧮 1. Lot Manager & Cumulative CV%",
        "📋 2. Saved Quarterly CV Summary",
    ])

    with tab_calc:
        # ======================================================================
        # STEP 1: CONFIGURATION (STATE PERSISTENCE + LOCK STEP 1)
        # ======================================================================
        with st.container(border=True):
            step1_locked = render_step_lock_header(
                title_md="#### :material/tune: 1. Configuration",
                lock_key="_lock_cv_step1",
                step_label="Step 1",
                unlock_also_keys=["_lock_cv_step2"],
            )

            c_q, c_yr, c_inst, c_test, c_lv = st.columns([0.85, 0.65, 1.70, 1.80, 0.80], vertical_alignment="bottom")

            def _reset_segments_default():
                default_df = _make_segments_df([])
                st.session_state["cv_sd_seg_df"] = default_df
                st.session_state["cv_sd_seg_seed"] = default_df.copy()
                st.session_state["cv_sd_seg_ver"] = int(st.session_state.get("cv_sd_seg_ver", 0)) + 1

            def _on_cv_context_change(_val=None):
                st.session_state["cv_lot_edit_mode"] = "+ New Lot"
                st.session_state["_lock_cv_step2"] = False
                _reset_segments_default()

            q_idx_map = {q_no: label for q_no, label, _ in QUARTER_OPTIONS}
            sel_q_no = persistent_selectbox(
                c_q,
                label="Quarter",
                options=[1, 2, 3, 4],
                persist_key="_persist_cv_q_no",
                default_value=3,
                format_func=lambda x: q_idx_map[x],
                disabled=step1_locked,
                on_value_change=_on_cv_context_change,
            )
            sel_year = persistent_selectbox(
                c_yr,
                label="Year",
                options=years_in_db,
                persist_key="_persist_cv_year",
                default_value=years_in_db[0],
                disabled=step1_locked,
                on_value_change=_on_cv_context_change,
            )
            active_quarter_period = f"Q{sel_q_no}/{sel_year}"

            inst_set = set()
            if not df_eqa.empty:
                inst_set.update(df_eqa["instrument_name"].dropna().unique().tolist())
            if not df_lots.empty:
                inst_set.update(df_lots["instrument_name"].dropna().unique().tolist())
            inst_list = sorted([x for x in inst_set if str(x).strip()])

            sel_inst = persistent_selectbox(
                c_inst,
                label="Instrument",
                options=inst_list,
                persist_key="_persist_cv_inst",
                default_value=inst_list[0],
                disabled=step1_locked,
                on_value_change=_on_cv_context_change,
            )

            catalog_map: Dict[str, Tuple[str, str, str]] = {}
            if not df_eqa.empty:
                df_inst_eqa = df_eqa[df_eqa["instrument_name"] == sel_inst]
                for t_code, grp in df_inst_eqa.groupby("test_code"):
                    c_str = str(t_code).strip()
                    f_str = str(grp["test_full_name"].iloc[0]).strip() if not grp.empty else c_str
                    u_str = str(grp["unit"].dropna().iloc[0]).strip() if not grp["unit"].dropna().empty else ""
                    catalog_map[c_str.upper()] = (c_str, f_str, u_str)

            if not df_lots.empty:
                df_inst_lots = df_lots[df_lots["instrument_name"] == sel_inst]
                for _, r in df_inst_lots.iterrows():
                    c_str = str(r.get("test_code", "")).strip()
                    if c_str and c_str.upper() not in catalog_map:
                        catalog_map[c_str.upper()] = (
                            c_str,
                            str(r.get("test_full_name", "") or c_str).strip(),
                            str(r.get("unit", "") or "").strip(),
                        )

            test_items = sorted(catalog_map.values(), key=lambda x: x[0].upper())
            test_codes_list = [x[0] for x in test_items]

            lot_cnt_by_test = {}
            if not df_lots.empty:
                sub_l_inst = df_lots[df_lots["instrument_name"] == sel_inst]
                for tc, grp in sub_l_inst.groupby("test_code"):
                    lot_cnt_by_test[str(tc).upper()] = len(grp)

            test_label_map = {
                x[0]: f"{x[0]} — {x[1]} ({lot_cnt_by_test.get(x[0].upper(), 0)} lots)"
                for x in test_items
            }

            saved_tests_in_quarter = set()
            if not df_saved_all.empty:
                sub_q_saved = df_saved_all[
                    (df_saved_all["instrument_name"].astype(str).str.strip().str.lower() == sel_inst.strip().lower())
                    & (df_saved_all["quarter_period"].astype(str).str.strip().str.lower() == active_quarter_period.lower())
                ]
                saved_tests_in_quarter = set(sub_q_saved["test_code"].astype(str).str.strip().str.upper().tolist())

            sel_test = persistent_selectbox(
                c_test,
                label="Analyte",
                options=test_codes_list,
                persist_key=f"_persist_cv_test::{sel_inst}",
                default_value=test_codes_list[0],
                format_func=lambda k: ("✅ " if k.strip().upper() in saved_tests_in_quarter else "") + test_label_map.get(k, k),
                disabled=step1_locked,
                on_value_change=_on_cv_context_change,
            )

            num_levels = persistent_selectbox(
                c_lv,
                label="Levels",
                options=[2, 3, 1],
                persist_key=f"_persist_cv_levels::{sel_inst}",
                default_value=2,
                format_func=lambda x: f"{x} Levels" if x > 1 else "1 Level",
                disabled=step1_locked,
            )

            cur_test_info = catalog_map.get(sel_test.upper(), (sel_test, sel_test, ""))
            full_name_str = cur_test_info[1]
            unit_str = cur_test_info[2]

            level_names = (
                ["Level 1 (LOW)", "Level 2 (HIGH)"]
                if num_levels == 2
                else (["Level 1 (LOW)", "Level 2 (MID)", "Level 3 (HIGH)"] if num_levels == 3 else ["Level 1"])
            )

            df_test_lots = (
                df_lots[
                    (df_lots["instrument_name"].astype(str).str.lower() == sel_inst.lower())
                    & (df_lots["test_code"].astype(str).str.upper() == sel_test.upper())
                ].copy()
                if not df_lots.empty
                else pd.DataFrame(columns=df_lots.columns if not df_lots.empty else [])
            )

            active_lots_cnt = (
                int((df_test_lots["lot_status"].astype(str).str.lower() == "active").sum())
                if not df_test_lots.empty
                else 0
            )

            render_html(f"""
            <div class="history-meta-bar" style="margin-top:4px; margin-bottom:2px;">
                <span>📌 <b>Period:</b> <span class="date-pill">{active_quarter_period}</span></span>
                <span>🔬 <b>Instrument:</b> <code>{sel_inst}</code></span>
                <span>🧪 <b>Analyte:</b> <b>{sel_test}</b> ({unit_str or '-'})</span>
                <span>📦 <b>Saved Lots ({sel_test}):</b> <span class="lot-pill">{len(df_test_lots)} ({active_lots_cnt} Active)</span></span>
                <span>✅ <b>Saved ({active_quarter_period}):</b> <b>{len(saved_tests_in_quarter)}/{len(test_codes_list)}</b></span>
            </div>
            """)

        # ======================================================================
        # STEP 2: ADD / UPDATE IQC LOT — TÁCH RÕ CỤM THÔNG TIN, CỤM SD & CỤM MEAN
        # ======================================================================
        with st.container(border=True):
            analyte_heading = _format_analyte_heading(sel_test, full_name_str)
            step2_locked = render_step_lock_header(
                title_md=f"#### :material/inventory_2: 2. Add / Update IQC Lot — {analyte_heading}",
                lock_key="_lock_cv_step2",
                step_label="Step 2",
                lock_also_keys=["_lock_cv_step1"],
            )

            existing_lot_opts = ["+ New Lot"]
            lot_lookup: Dict[str, Dict[str, Any]] = {}
            if not df_test_lots.empty:
                for _, r in df_test_lots.iterrows():
                    p_txt = _format_lot_period(r.get("start_date", ""), r.get("cutoff_date", ""))
                    n_txt = f"n={int(r['n_points'])}" if _is_valid_pos_num(r.get("n_points")) else "n=Null"
                    seg_cnt = _count_lot_segments(r.get("sd_segments", ""))
                    seg_txt = f" • {seg_cnt} đợt SR" if seg_cnt > 1 else ""
                    lbl = f"[L{int(r['level_no'])}] Lot {r['lot_no']} ({p_txt} | {r['lot_status']} | {n_txt}{seg_txt})"
                    existing_lot_opts.append(lbl)
                    lot_lookup[lbl] = r.to_dict()

            mode_options = [
                "Auto (SD/Mean)",
                "Manual CV%",
                "CV% Only (Null Mean/SD/n)",
            ]

            cur_is_heme = sel_test.strip().upper() in HEMATOLOGY_NULL_DEFAULT_TESTS
            if (
                "cv_in_calc_mode" not in st.session_state
                or st.session_state.get("cv_prev_is_heme") != cur_is_heme
            ):
                st.session_state["cv_prev_is_heme"] = cur_is_heme
                st.session_state["cv_in_calc_mode"] = (
                    "CV% Only (Null Mean/SD/n)" if cur_is_heme else "Auto (SD/Mean)"
                )

            if "cv_lot_edit_mode" not in st.session_state or st.session_state["cv_lot_edit_mode"] not in existing_lot_opts:
                st.session_state["cv_lot_edit_mode"] = "+ New Lot"
            if "cv_in_lv" not in st.session_state:
                st.session_state["cv_in_lv"] = 1
            if int(st.session_state["cv_in_lv"]) > num_levels:
                st.session_state["cv_in_lv"] = num_levels
            if "cv_in_lotno" not in st.session_state:
                st.session_state["cv_in_lotno"] = ""
            if "cv_in_status" not in st.session_state:
                st.session_state["cv_in_status"] = "Active"
            if "cv_in_sdate" not in st.session_state:
                st.session_state["cv_in_sdate"] = _parse_date_safe(f"01/01/{sel_year}", date(2026, 1, 1))
            if "cv_in_cdate" not in st.session_state:
                st.session_state["cv_in_cdate"] = _parse_date_safe(date.today(), date.today())
            if "cv_in_mean" not in st.session_state:
                st.session_state["cv_in_mean"] = 100.0
            if "cv_in_sd" not in st.session_state:
                st.session_state["cv_in_sd"] = 2.0
            if "cv_in_cv_man" not in st.session_state:
                st.session_state["cv_in_cv_man"] = 2.0
            if "cv_in_n" not in st.session_state:
                st.session_state["cv_in_n"] = 20
            if "cv_sd_seg_df" not in st.session_state:
                st.session_state["cv_sd_seg_df"] = _make_segments_df([])
            if "cv_sd_seg_seed" not in st.session_state:
                st.session_state["cv_sd_seg_seed"] = st.session_state["cv_sd_seg_df"].copy()
            if "cv_sd_seg_ver" not in st.session_state:
                st.session_state["cv_sd_seg_ver"] = 0

            def _on_edit_lot_change(lot_map: Dict[str, Dict[str, Any]], max_lv: int):
                chosen = st.session_state.get("cv_lot_edit_mode", "+ New Lot")
                pre = lot_map.get(chosen)
                if not pre:
                    _reset_segments_default()
                    return

                lv_val = int(pre.get("level_no", 1) or 1)
                st.session_state["cv_in_lv"] = min(max(1, lv_val), max_lv)
                st.session_state["cv_in_lotno"] = str(pre.get("lot_no", "")).strip()
                st.session_state["cv_in_status"] = (
                    "Closed" if str(pre.get("lot_status", "Active")).strip().lower() == "closed" else "Active"
                )
                st.session_state["cv_in_sdate"] = _parse_date_safe(
                    pre.get("start_date"), date(int(sel_year), 1, 1)
                )
                st.session_state["cv_in_cdate"] = _parse_date_safe(
                    pre.get("cutoff_date"), date.today()
                )

                if not _is_valid_pos_num(pre.get("n_points")):
                    st.session_state["cv_in_calc_mode"] = "CV% Only (Null Mean/SD/n)"
                    st.session_state["cv_in_cv_man"] = (
                        max(0.001, float(pre.get("cv_pct")))
                        if _is_valid_pos_num(pre.get("cv_pct"))
                        else 2.0
                    )
                else:
                    st.session_state["cv_in_calc_mode"] = "Auto (SD/Mean)"
                    st.session_state["cv_in_mean"] = (
                        float(pre.get("mean_val")) if _is_valid_pos_num(pre.get("mean_val")) else 100.0
                    )
                    st.session_state["cv_in_sd"] = (
                        float(pre.get("sd_val")) if _is_valid_pos_num(pre.get("sd_val")) else 2.0
                    )
                    st.session_state["cv_in_cv_man"] = (
                        max(0.001, float(pre.get("cv_pct")))
                        if _is_valid_pos_num(pre.get("cv_pct"))
                        else 2.0
                    )
                    st.session_state["cv_in_n"] = max(1, int(float(pre.get("n_points"))))

                    loaded_seg_df = _parse_sd_segments_to_df(
                        raw_segments=pre.get("sd_segments", ""),
                        fallback_sd=pre.get("sd_val"),
                        fallback_n=pre.get("n_points"),
                    )
                    st.session_state["cv_sd_seg_df"] = loaded_seg_df.copy()
                    st.session_state["cv_sd_seg_seed"] = loaded_seg_df.copy()
                    st.session_state["cv_sd_seg_ver"] = int(st.session_state.get("cv_sd_seg_ver", 0)) + 1

            # --- KHỐI A: THÔNG TIN CHUNG CỦA LÔ QC ---
            r1_c1, r1_c2, r1_c3, r1_c4, r1_c5, r1_c6 = st.columns(
                [1.25, 0.95, 0.85, 0.85, 1.25, 1.25], vertical_alignment="bottom"
            )

            r1_c1.selectbox(
                "Edit Existing / New",
                options=existing_lot_opts,
                key="cv_lot_edit_mode",
                on_change=_on_edit_lot_change,
                args=(lot_lookup, num_levels),
                disabled=step2_locked,
            )

            sel_lv_no = r1_c2.selectbox(
                "QC Level",
                options=list(range(1, num_levels + 1)),
                format_func=lambda idx: level_names[idx - 1],
                key="cv_in_lv",
                disabled=step2_locked,
            )

            lot_no_in = r1_c3.text_input(
                "Lot No",
                placeholder="e.g., 62159",
                key="cv_in_lotno",
                disabled=step2_locked,
            )

            status_in = r1_c4.selectbox(
                "Lot Status",
                options=["Active", "Closed"],
                format_func=lambda s: "🟢 Active" if s == "Active" else "🔒 Closed",
                key="cv_in_status",
                disabled=step2_locked,
            )

            from_date_in = r1_c5.date_input(
                "From Date (Từ ngày)",
                min_value=MIN_PICK_DATE,
                max_value=MAX_PICK_DATE,
                format="DD/MM/YYYY",
                key="cv_in_sdate",
                disabled=step2_locked,
            )

            to_date_in = r1_c6.date_input(
                "To Date (Đến ngày)",
                min_value=MIN_PICK_DATE,
                max_value=MAX_PICK_DATE,
                format="DD/MM/YYYY",
                key="cv_in_cdate",
                disabled=step2_locked,
            )

            render_html('<hr style="border:none; border-top:1px dashed #C8E6C9; margin:10px 0 8px 0;">')

            # --- THANH CHỌN CHẾ ĐỘ NHẬP CV% (CỐ ĐỊNH 1 VỊ TRÍ CHO CẢ 3 CHẾ ĐỘ) ---
            mode_c1, mode_c2 = st.columns([1.45, 3.55], vertical_alignment="bottom")
            calc_mode = mode_c1.selectbox(
                "CV% Input Mode",
                options=mode_options,
                key="cv_in_calc_mode",
                disabled=step2_locked,
            )

            is_auto_mode = (calc_mode == "Auto (SD/Mean)")
            is_null_mode = (calc_mode == "CV% Only (Null Mean/SD/n)")

            if is_auto_mode:
                mode_hint = "💡 <b>Cụm trái:</b> Nhập 1 dòng SD & n (nếu không set range) hoặc thêm nhiều đợt để gộp SD pooled &nbsp;|&nbsp; <b>Cụm phải:</b> Nhập Mean tích lũy để tính CV%."
            elif is_null_mode:
                mode_hint = "💡 Chế độ <b>Huyết học / chỉ nhập CV%</b>: Mean, SD và n được lưu dạng <code>Null</code>."
            else:
                mode_hint = "💡 Chế độ <b>Manual CV%</b>: Nhập trực tiếp Mean, SD, CV% và tổng số điểm n của lô QC."

            with mode_c2:
                render_html(f"""
                <div style="background-color:#F4FAF6; border:1px solid #DCEEE0; border-radius:7px; padding:7px 11px; font-size:0.77rem; color:#334E68; height:36px; display:flex; align-items:center; overflow:hidden; white-space:nowrap; text-overflow:ellipsis;">
                    <span>{mode_hint}</span>
                </div>
                """)

            sd_segments_to_save = ""
            save_clicked = False

            if is_auto_mode:
                def _add_sd_segment_cb():
                    cur_df = st.session_state.get("cv_sd_seg_df")
                    if not isinstance(cur_df, pd.DataFrame) or cur_df.empty:
                        cur_df = _make_segments_df([])
                    next_idx = len(cur_df) + 1
                    new_row = _make_segments_df([{
                        SEG_COL_NAME: f"Đợt {next_idx}",
                        SEG_COL_SD: float("nan"),
                        SEG_COL_N: float("nan"),
                    }])
                    merged = pd.concat([cur_df.reset_index(drop=True), new_row], ignore_index=True)
                    st.session_state["cv_sd_seg_df"] = merged
                    st.session_state["cv_sd_seg_seed"] = merged.copy()
                    st.session_state["cv_sd_seg_ver"] = int(st.session_state.get("cv_sd_seg_ver", 0)) + 1

                def _del_sd_segment_cb():
                    cur_df = st.session_state.get("cv_sd_seg_df")
                    if isinstance(cur_df, pd.DataFrame) and len(cur_df) > 1:
                        trimmed = cur_df.iloc[:-1].copy().reset_index(drop=True)
                        st.session_state["cv_sd_seg_df"] = trimmed
                        st.session_state["cv_sd_seg_seed"] = trimmed.copy()
                        st.session_state["cv_sd_seg_ver"] = int(st.session_state.get("cv_sd_seg_ver", 0)) + 1

                def _reset_sd_segment_cb():
                    blank_one = _make_segments_df([{
                        SEG_COL_NAME: "Đợt 1",
                        SEG_COL_SD: float("nan"),
                        SEG_COL_N: float("nan"),
                    }])
                    st.session_state["cv_sd_seg_df"] = blank_one
                    st.session_state["cv_sd_seg_seed"] = blank_one.copy()
                    st.session_state["cv_sd_seg_ver"] = int(st.session_state.get("cv_sd_seg_ver", 0)) + 1

                col_sd_cluster, col_mean_cluster = st.columns([2.55, 2.45], gap="medium")

                # ==============================================================
                # CỤM 1 (TRÁI): GOM TOÀN BỘ PHẦN SD + NÚT THÊM/BỚT + SD POOLED
                # ==============================================================
                with col_sd_cluster:
                    with st.container(border=True):
                        render_html("""
                        <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:6px;">
                            <div style="font-size:0.84rem; font-weight:800; color:#0A2540;">📐 Cụm SD — Các đợt Set Range</div>
                            <span style="font-size:0.71rem; font-weight:700; color:#2E7D32; background:#E6F4EA; border:1px solid #A5D6A7; border-radius:999px; padding:1px 8px;">CLSI C24-A4</span>
                        </div>
                        """)

                        seg_editor_key = f"cv_sd_seg_editor_{st.session_state['cv_sd_seg_ver']}_{int(step2_locked)}"
                        if seg_editor_key not in st.session_state:
                            st.session_state["cv_sd_seg_seed"] = st.session_state["cv_sd_seg_df"].copy().reset_index(drop=True)

                        edited_seg_df = st.data_editor(
                            st.session_state["cv_sd_seg_seed"],
                            num_rows="fixed",
                            hide_index=True,
                            use_container_width=True,
                            column_config={
                                SEG_COL_NAME: st.column_config.TextColumn(
                                    "Đợt set range",
                                    width="medium",
                                    disabled=step2_locked,
                                ),
                                SEG_COL_SD: st.column_config.NumberColumn(
                                    f"SD ({unit_str or 'val'})",
                                    min_value=0.0,
                                    max_value=100000.0,
                                    step=0.001,
                                    format="%.4f",
                                    width="small",
                                    disabled=step2_locked,
                                ),
                                SEG_COL_N: st.column_config.NumberColumn(
                                    "n (điểm)",
                                    min_value=1,
                                    max_value=10000,
                                    step=1,
                                    format="%d",
                                    width="small",
                                    disabled=step2_locked,
                                ),
                            },
                            key=seg_editor_key,
                        )
                        st.session_state["cv_sd_seg_df"] = edited_seg_df.copy()

                        # 3 nút thao tác đặt ngay dưới bảng SD (cùng 1 cụm)
                        cur_seg_len = len(edited_seg_df)
                        sb1, sb2, sb3 = st.columns(3)
                        sb1.button(
                            ":material/add: Thêm đợt",
                            type="secondary",
                            use_container_width=True,
                            disabled=step2_locked,
                            on_click=_add_sd_segment_cb,
                            key="cv_btn_add_seg",
                        )
                        sb2.button(
                            ":material/remove: Bớt đợt",
                            type="secondary",
                            use_container_width=True,
                            disabled=(step2_locked or cur_seg_len <= 1),
                            on_click=_del_sd_segment_cb,
                            key="cv_btn_del_seg",
                        )
                        sb3.button(
                            ":material/restart_alt: Reset",
                            type="secondary",
                            use_container_width=True,
                            disabled=step2_locked,
                            on_click=_reset_sd_segment_cb,
                            key="cv_btn_rst_seg",
                        )

                        pooled_res = _calc_sd_pooled_from_segments(edited_seg_df)
                        sd_pooled_raw = pooled_res["sd_pooled_raw"]
                        sd_pooled_4dec = pooled_res["sd_pooled_4dec"]
                        total_n_lot = pooled_res["total_n"]
                        k_segs = pooled_res["k"]

                        sd_disp_str = f"{sd_pooled_4dec:.4f}" if pooled_res["has_valid"] else "-"
                        n_disp_str = f"{total_n_lot} ({k_segs} đợt)" if pooled_res["has_valid"] else "-"
                        unit_badge = f" {unit_str}" if (pooled_res["has_valid"] and unit_str) else ""

                        warn_msgs = []
                        if pooled_res["invalid_n_rows"]:
                            warn_msgs.append(f"⚠️ {', '.join(pooled_res['invalid_n_rows'])} cần n > 1")
                        if pooled_res["has_valid"] and total_n_lot < 20:
                            warn_msgs.append(f"⚠️ Total N = {total_n_lot} < 20")
                        warn_banner = (
                            f'<div style="margin-top:6px; font-size:0.75rem; font-weight:700; color:#B45309;">{" • ".join(warn_msgs)}</div>'
                            if warn_msgs
                            else ""
                        )

                        render_html(f"""
                        <div style="background-color:#F4FAF6; border:1px solid #C8E6C9; border-radius:7px; padding:8px 10px; margin-top:8px;">
                            <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:8px;">
                                <div style="font-size:0.79rem; color:#1B4F72;">
                                    SD tích lũy (Pool): <b style="font-family:'JetBrains Mono',monospace; font-size:0.95rem; color:#0A2540;">{sd_disp_str}{unit_badge}</b>
                                </div>
                                <div style="font-size:0.79rem; color:#1B4F72;">
                                    Tổng điểm N: <b style="font-family:'JetBrains Mono',monospace; font-size:0.90rem; color:#1B5E20;">{n_disp_str}</b>
                                </div>
                            </div>
                            {warn_banner}
                            <details style="margin-top:6px; border-top:1px dashed #CBE6D0; padding-top:5px;">
                                <summary style="cursor:pointer; font-size:0.74rem; font-weight:600; color:#2E7D32; list-style:none;">▸ Xem chi tiết công thức SD pooled</summary>
                                <div style="margin-top:4px; font-family:'JetBrains Mono',monospace; font-size:0.73rem; color:#334E68; word-break:break-word; line-height:1.45;">
                                    {pooled_res['formula_detail']}
                                </div>
                            </details>
                        </div>
                        """)

                # ==============================================================
                # CỤM 2 (PHẢI): GOM MEAN TÍCH LŨY + KẾT QUẢ CV% + LƯU LÔ
                # ==============================================================
                with col_mean_cluster:
                    with st.container(border=True):
                        render_html("""
                        <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:6px;">
                            <div style="font-size:0.84rem; font-weight:800; color:#0A2540;">🎯 Cụm Mean & Kết quả CV% tích lũy</div>
                            <span style="font-size:0.71rem; font-weight:700; color:#1B4F72; background:#E3F2FD; border:1px solid #90CAF9; border-radius:999px; padding:1px 8px;">Auto CV%</span>
                        </div>
                        """)

                        mean_in = st.number_input(
                            f"Mean tích lũy toàn lot ({unit_str or 'val'})",
                            min_value=0.0,
                            max_value=1000000.0,
                            step=0.1,
                            format="%.3f",
                            key="cv_in_mean",
                            disabled=step2_locked,
                        )

                        auto_cv = round((sd_pooled_raw / float(mean_in)) * 100.0, 3) if (float(mean_in) > 0 and pooled_res["has_valid"]) else 0.0
                        cv_in = float(auto_cv)
                        mean_to_save: Optional[float] = float(mean_in)
                        sd_to_save: Optional[float] = float(sd_pooled_4dec) if pooled_res["has_valid"] else None
                        n_to_save: Optional[int] = int(total_n_lot) if pooled_res["has_valid"] else None
                        sd_segments_to_save = (
                            json.dumps(pooled_res["valid_segments"], ensure_ascii=False)
                            if pooled_res["valid_segments"]
                            else ""
                        )

                        if cv_in > 0:
                            cv_formula_line = f"SD pool ({sd_pooled_4dec:.4f}) ÷ Mean ({float(mean_in):.3f}) × 100"
                            if total_n_lot >= 20:
                                badge_cv = format_status_badge_html("PASS")
                            else:
                                badge_cv = format_status_badge_html(f"WARN (N={total_n_lot}<20)")
                            cv_box_bg = "#EEF8F0"
                            cv_box_border = "#81C784"
                            cv_val_color = "#1B5E20"
                            cv_main_txt = f"{cv_in:.3f}%"
                        else:
                            cv_formula_line = "Nhập Mean > 0 và ít nhất 1 đợt SD hợp lệ (n > 1)"
                            badge_cv = format_status_badge_html("CHƯA ĐỦ DỮ LIỆU")
                            cv_box_bg = "#FAFDFB"
                            cv_box_border = "#C8E6C9"
                            cv_val_color = "#64748B"
                            cv_main_txt = "—"

                        render_html(f"""
                        <div style="background-color:{cv_box_bg}; border:1.5px solid {cv_box_border}; border-left:5px solid #2E7D32; border-radius:9px; padding:12px 14px; margin:10px 0 12px 0;">
                            <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:4px;">
                                <span style="font-size:0.77rem; font-weight:700; color:#1B4F72; text-transform:uppercase; letter-spacing:0.03em;">CV% tích lũy của Lot</span>
                                {badge_cv}
                            </div>
                            <div style="font-family:'JetBrains Mono',monospace; font-size:1.65rem; font-weight:800; color:{cv_val_color}; line-height:1.2; margin:2px 0 6px 0;">
                                {cv_main_txt}
                            </div>
                            <div style="font-family:'JetBrains Mono',monospace; font-size:0.75rem; color:#334E68; padding-top:6px; border-top:1px dashed #B9E2C2;">
                                {cv_formula_line}
                            </div>
                        </div>
                        """)

                        save_clicked = st.button(
                            ":material/save: Save Lot Data",
                            type="primary",
                            use_container_width=True,
                            disabled=step2_locked,
                            key="cv_btn_save_lot_auto",
                        )
            else:
                r2_c2, r2_c3, r2_c4, r2_c5, r2_c6 = st.columns(
                    [1.0, 1.0, 1.0, 1.1, 1.25], vertical_alignment="bottom"
                )

                if is_null_mode:
                    r2_c2.text_input(
                        f"Mean ({unit_str or 'val'})",
                        value="Null",
                        disabled=True,
                        key="cv_null_mean_disp",
                    )
                    r2_c3.text_input(
                        f"SD ({unit_str or 'val'})",
                        value="Null",
                        disabled=True,
                        key="cv_null_sd_disp",
                    )
                    cv_in = r2_c4.number_input(
                        "CV % (Manual)",
                        min_value=0.001,
                        max_value=200.0,
                        step=0.05,
                        format="%.3f",
                        key="cv_in_cv_man",
                        disabled=step2_locked,
                    )
                    r2_c5.text_input(
                        "Total QC Points (n)",
                        value="Null",
                        disabled=True,
                        key="cv_null_n_disp",
                    )
                    mean_to_save = None
                    sd_to_save = None
                    n_to_save = None
                else:
                    mean_in = r2_c2.number_input(
                        f"Mean ({unit_str or 'val'})",
                        min_value=0.0,
                        max_value=1000000.0,
                        step=0.1,
                        format="%.3f",
                        key="cv_in_mean",
                        disabled=step2_locked,
                    )
                    sd_in = r2_c3.number_input(
                        f"SD ({unit_str or 'val'})",
                        min_value=0.0,
                        max_value=100000.0,
                        step=0.01,
                        format="%.4f",
                        key="cv_in_sd",
                        disabled=step2_locked,
                    )
                    cv_in = r2_c4.number_input(
                        "CV % (Manual)",
                        min_value=0.001,
                        max_value=200.0,
                        step=0.05,
                        format="%.3f",
                        key="cv_in_cv_man",
                        disabled=step2_locked,
                    )
                    n_points_in = r2_c5.number_input(
                        "Total QC Points (n)",
                        min_value=1,
                        max_value=10000,
                        step=1,
                        key="cv_in_n",
                        disabled=step2_locked,
                    )
                    mean_to_save = float(mean_in)
                    sd_to_save = float(sd_in)
                    n_to_save = int(n_points_in)

                save_clicked = r2_c6.button(
                    ":material/save: Save Lot Data",
                    type="primary",
                    use_container_width=True,
                    disabled=step2_locked,
                    key="cv_btn_save_lot_other",
                )

            if save_clicked:
                if not str(lot_no_in).strip():
                    queue_popup("Missing Lot No", "Please enter a Lot Number before saving.", "warning")
                    st.rerun()
                elif is_auto_mode and (mean_to_save is None or mean_to_save <= 0 or sd_to_save is None or sd_to_save <= 0):
                    queue_popup(
                        "Thiếu thông số tính SD pooled / CV%",
                        "Vui lòng nhập Mean tích lũy > 0 và ít nhất 1 đợt set range hợp lệ (SD > 0, n > 1).",
                        "warning",
                    )
                    st.rerun()
                elif float(cv_in) <= 0:
                    queue_popup("Invalid CV%", "CV% must be greater than 0.", "warning")
                    st.rerun()
                else:
                    from_date_str = from_date_in.strftime("%d/%m/%Y") if isinstance(from_date_in, date) else ""
                    to_date_str = to_date_in.strftime("%d/%m/%Y") if isinstance(to_date_in, date) else ""

                    seg_note = ""
                    if is_null_mode:
                        seg_note = "Null Mean/SD/n"
                    elif is_auto_mode and sd_segments_to_save:
                        seg_n_cnt = _count_lot_segments(sd_segments_to_save)
                        if seg_n_cnt > 1:
                            seg_note = f"SD pooled ({seg_n_cnt} đợt set range)"

                    save_iqc_lot(
                        instrument_name=sel_inst,
                        test_code=sel_test,
                        test_full_name=full_name_str,
                        unit=unit_str,
                        level_no=int(sel_lv_no),
                        level_name=level_names[int(sel_lv_no) - 1],
                        lot_no=str(lot_no_in).strip(),
                        start_date=from_date_str,
                        cutoff_date=to_date_str,
                        lot_status=status_in,
                        mean_val=mean_to_save,
                        sd_val=sd_to_save,
                        cv_pct=float(cv_in),
                        n_points=n_to_save,
                        notes=seg_note,
                        sd_segments=sd_segments_to_save,
                    )
                    period_saved = _format_lot_period(from_date_str, to_date_str)
                    n_msg = "n=Null" if n_to_save is None else f"n={n_to_save}"
                    sd_msg = f"SD pool = {sd_to_save:.4f}, " if (is_auto_mode and sd_to_save is not None) else ""
                    queue_popup(
                        "Saved Lot Successfully",
                        f"Saved Lot {lot_no_in} ({period_saved} | {level_names[int(sel_lv_no) - 1]}: {sd_msg}CV = {float(cv_in):.3f}%, {n_msg}).",
                        "success",
                    )
                    st.rerun()

        # ======================================================================
        # STEP 3: SELECT LOTS BY LEVEL & CALCULATE CUMULATIVE CV%
        # ======================================================================
        saved_lots_by_lv: Dict[int, set] = {}
        if not df_saved_all.empty:
            sub_s = df_saved_all[
                (df_saved_all["instrument_name"].astype(str).str.strip().str.lower() == sel_inst.strip().lower())
                & (df_saved_all["test_code"].astype(str).str.strip().str.upper() == sel_test.strip().upper())
                & (df_saved_all["quarter_period"].astype(str).str.strip().str.lower() == active_quarter_period.lower())
            ]
            for _, s_row in sub_s.iterrows():
                lv_no = int(s_row.get("level_no", 1) or 1)
                l_raw = str(s_row.get("selected_lots", ""))
                l_items = {
                    x.split("(")[0].strip()
                    for x in l_raw.split(",")
                    if x.strip() and x.strip() != "-"
                }
                if l_items:
                    saved_lots_by_lv[lv_no] = l_items

        with st.container(border=True):
            st.markdown(f"#### :material/calculate: 3. Select Lots & Cumulative CV% — **{active_quarter_period}**")

            if df_test_lots.empty:
                render_html(f'<div class="search-result-pill">No IQC Lots recorded for <b>{sel_test}</b> ({sel_inst}). Please add a lot in Step 2 above.</div>')
            else:
                lv_cols = st.columns(num_levels)
                records_to_save = []

                for idx in range(num_levels):
                    lv_no = idx + 1
                    lv_title = level_names[idx]
                    df_lv_lots = df_test_lots[df_test_lots["level_no"] == lv_no].copy().reset_index(drop=True)

                    with lv_cols[idx]:
                        st.markdown(f"##### 📌 {lv_title}")
                        if df_lv_lots.empty:
                            render_html(f'<div class="search-result-pill">No lots for {lv_title}.</div>')
                            records_to_save.append({
                                "instrument_name": sel_inst,
                                "test_code": sel_test,
                                "unit": unit_str,
                                "level_no": lv_no,
                                "level_name": lv_title,
                                "n_lots": 0,
                                "selected_lots": "-",
                                "total_points": None,
                                "pooled_mean": None,
                                "chosen_cv_pct": 0.0,
                            })
                        else:
                            df_lv_lots["usage_period"] = [
                                _format_lot_period(r.get("start_date", ""), r.get("cutoff_date", ""))
                                for _, r in df_lv_lots.iterrows()
                            ]
                            saved_set = saved_lots_by_lv.get(lv_no, set())
                            if saved_set:
                                df_lv_lots["use_lot"] = [
                                    str(l_no).strip() in saved_set for l_no in df_lv_lots["lot_no"].tolist()
                                ]
                            else:
                                df_lv_lots["use_lot"] = [i == 0 for i in range(len(df_lv_lots))]

                            editor_cols = [
                                "use_lot", "lot_no", "usage_period", "lot_status",
                                "mean_val", "sd_val", "cv_pct", "n_points"
                            ]
                            edited_lv_df = st.data_editor(
                                df_lv_lots[editor_cols],
                                column_config={
                                    "use_lot": st.column_config.CheckboxColumn("☑️ Use", width="small", default=False),
                                    "lot_no": st.column_config.TextColumn("Lot No", width="small", disabled=True),
                                    "usage_period": st.column_config.TextColumn("Period (From – To)", width="medium", disabled=True),
                                    "lot_status": st.column_config.TextColumn("Status", width="small", disabled=True),
                                    "mean_val": st.column_config.NumberColumn("Mean", format="%.2f", width="small", disabled=True),
                                    "sd_val": st.column_config.NumberColumn("SD (Pool)", format="%.4f", width="small", disabled=True),
                                    "cv_pct": st.column_config.NumberColumn("CV %", format="%.3f%%", width="small", disabled=True),
                                    "n_points": st.column_config.NumberColumn("n", format="%d", width="small", disabled=True),
                                },
                                use_container_width=True,
                                hide_index=True,
                                key=f"cv_lot_editor_{active_quarter_period}_{sel_inst}_{sel_test}_lv{lv_no}",
                            )

                            sel_mask = edited_lv_df["use_lot"] == True
                            sub_selected = df_lv_lots.loc[sel_mask.index[sel_mask]]
                            metrics = _calc_pooled_cv(sub_selected)

                            tot_n = metrics["total_points"]
                            p_mean = metrics["pooled_mean_3dec"]
                            mean_disp = f"{p_mean:.3f} {unit_str}" if p_mean is not None else "Null"

                            if metrics["n_lots"] == 0:
                                badge_html = format_status_badge_html("EMPTY")
                                box_cls = "eval-result-fail"
                            elif tot_n is None or tot_n >= 20:
                                badge_html = format_status_badge_html("PASS")
                                box_cls = "eval-result-pass"
                            else:
                                badge_html = format_status_badge_html(f"WARN (N={tot_n}<20)")
                                box_cls = "eval-result-fail"

                            render_html(f"""
                            <div class="eval-result-box {box_cls}" style="margin-bottom:8px;">
                                <span><b>{lv_title}</b> (Mean: <code>{mean_disp}</code> | Lots: <code>{metrics['n_lots']}</code>)</span>
                                {badge_html}
                            </div>
                            """)

                            m_a, m_b = st.columns(2)
                            m_a.metric("Cumulative CV %", f"{metrics['pooled_cv_3dec']:.3f}%")
                            m_b.metric("Total Points (N)", "Null" if tot_n is None else f"{tot_n} pts")

                            render_html(f"""
                            <div class="history-meta-bar">
                                <span><b>Lots (From – To):</b> <code>{metrics['lots_str']}</code></span>
                                <span><b>Formula:</b> <code>{metrics['formula_detail']}</code></span>
                            </div>
                            """)

                            records_to_save.append({
                                "instrument_name": sel_inst,
                                "test_code": sel_test,
                                "unit": unit_str,
                                "level_no": lv_no,
                                "level_name": lv_title,
                                "n_lots": metrics["n_lots"],
                                "selected_lots": metrics["lots_str"],
                                "total_points": tot_n,
                                "pooled_mean": p_mean,
                                "chosen_cv_pct": metrics["pooled_cv_3dec"],
                            })

                act_b1, act_b2, act_b3 = st.columns([1.5, 2.3, 1.2], vertical_alignment="bottom")
                if act_b1.button(
                    f":material/save: Save CV% to {active_quarter_period}",
                    type="primary",
                    use_container_width=True,
                ):
                    valid_records = [r for r in records_to_save if r["n_lots"] > 0]
                    if not valid_records:
                        queue_popup(
                            "Incomplete Lot Selection",
                            "Please select at least 1 lot before saving.",
                            "warning",
                        )
                    else:
                        save_cv_summary_records(
                            instrument_name=sel_inst,
                            test_code=sel_test,
                            level_records=valid_records,
                            quarter_period=active_quarter_period,
                        )
                        queue_popup(
                            "Saved Successfully",
                            f"Saved Cumulative CV% for {sel_test} ({sel_inst}) to {active_quarter_period}.",
                            "success",
                        )
                    st.rerun()

                del_lot_map = {
                    f"[#{int(r['id'])}] {r['level_name']} — Lot {r['lot_no']} ({_format_lot_period(r.get('start_date', ''), r.get('cutoff_date', ''))} | CV={r['cv_pct']:.3f}%)": int(r["id"])
                    for _, r in df_test_lots.iterrows()
                }
                sel_del_lot = act_b2.selectbox(
                    "Select Lot to delete",
                    options=list(del_lot_map.keys()),
                    label_visibility="collapsed",
                    key=f"del_lot_sel_{sel_inst}_{sel_test}",
                )
                if act_b3.button(":material/delete: Delete Lot", type="secondary", use_container_width=True):
                    delete_iqc_lot(del_lot_map[sel_del_lot])
                    queue_popup("Deleted Lot", f"Removed {sel_del_lot}.", "error")
                    st.rerun()

    # ==========================================================================
    # TAB 2: QUARTERLY CUMULATIVE CV SUMMARY TABLE (Q1, Q2, Q3, Q4)
    # ==========================================================================
    with tab_saved:
        df_saved = get_all_cv_summaries()
        with st.container(border=True):
            st.markdown("#### :material/table_chart: Quarterly Cumulative CV% Summary")

            if df_saved.empty:
                st.write("No saved Cumulative CV% records yet.")
            else:
                f_col1, f_col2, f_col3 = st.columns([1.0, 1.8, 1.4], vertical_alignment="bottom")

                saved_years = sorted(
                    list({
                        int(q.split("/")[-1])
                        for q in df_saved["quarter_period"].dropna().unique().tolist()
                        if "/" in str(q) and str(q).split("/")[-1].isdigit()
                    } | {int(sel_year)}),
                    reverse=True,
                )
                sel_view_year = f_col1.selectbox(
                    "Year",
                    options=saved_years,
                    index=0,
                    key="cv_saved_view_year_sel",
                )

                saved_inst_opts = ["All Instruments"] + sorted(df_saved["instrument_name"].dropna().unique().tolist())
                sel_view_inst = f_col2.selectbox(
                    "Instrument",
                    options=saved_inst_opts,
                    key="cv_saved_view_inst_sel",
                )

                df_filtered_saved = df_saved.copy()
                if sel_view_inst != "All Instruments":
                    df_filtered_saved = df_filtered_saved[df_filtered_saved["instrument_name"] == sel_view_inst]

                full_year_buf = io.BytesIO()
                with pd.ExcelWriter(full_year_buf, engine="openpyxl") as writer:
                    for q_i in [1, 2, 3, 4]:
                        q_code_i = f"Q{q_i}/{sel_view_year}"
                        sub_q_i = df_filtered_saved[
                            df_filtered_saved["quarter_period"].astype(str).str.lower() == q_code_i.lower()
                        ]
                        sheet_df = sub_q_i[[
                            "quarter_period", "instrument_name", "test_code", "unit", "level_name",
                            "pooled_mean", "n_lots", "selected_lots", "total_points", "chosen_cv_pct", "updated_at"
                        ]].copy()
                        sheet_df["pooled_mean"] = pd.to_numeric(sheet_df["pooled_mean"], errors="coerce").round(3)
                        sheet_df["chosen_cv_pct"] = pd.to_numeric(sheet_df["chosen_cv_pct"], errors="coerce").round(3)
                        sheet_df = sheet_df.rename(columns={
                            "quarter_period": "Quarter",
                            "instrument_name": "Instrument",
                            "test_code": "Analyte",
                            "unit": "Unit",
                            "level_name": "Level",
                            "pooled_mean": "Pooled Mean",
                            "n_lots": "Lots",
                            "selected_lots": "Selected Lots (From – To)",
                            "total_points": "Total Points (N)",
                            "chosen_cv_pct": "Cumulative CV %",
                            "updated_at": "Updated",
                        })
                        sheet_name = f"Q{q_i}_{sel_view_year}"
                        sheet_df.to_excel(writer, index=False, sheet_name=sheet_name)
                        _style_cv_worksheet(writer.sheets[sheet_name], sheet_df)

                all_q_fname = _build_excel_filename(
                    df_filtered_saved,
                    f"All_{sel_view_year}",
                    selected_inst=sel_view_inst,
                    suffix="CV",
                )
                f_col3.download_button(
                    f":material/download: Export Excel All (Q1–Q4 {sel_view_year})",
                    data=full_year_buf.getvalue(),
                    file_name=all_q_fname,
                    mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                    use_container_width=True,
                    key="dl_cv_full_year_quarters_btn",
                )

                q_counts = {}
                for q_i in [1, 2, 3, 4]:
                    q_code_i = f"Q{q_i}/{sel_view_year}"
                    sub_i = df_filtered_saved[
                        df_filtered_saved["quarter_period"].astype(str).str.lower() == q_code_i.lower()
                    ]
                    q_counts[q_i] = sub_i["test_code"].nunique()

                q_tabs = st.tabs([
                    f"📅 Q1 ({q_counts[1]})",
                    f"📅 Q2 ({q_counts[2]})",
                    f"📅 Q3 ({q_counts[3]})",
                    f"📅 Q4 ({q_counts[4]})",
                    f"📑 All ({len(df_filtered_saved)})",
                ])

                for idx_q, q_no in enumerate([1, 2, 3, 4]):
                    q_code = f"Q{q_no}/{sel_view_year}"
                    sub_df = df_filtered_saved[
                        df_filtered_saved["quarter_period"].astype(str).str.lower() == q_code.lower()
                    ]
                    with q_tabs[idx_q]:
                        _render_cv_quarter_summary_table(
                            df_q=sub_df,
                            quarter_code=q_code,
                            key_suffix=f"cv_q{q_no}_{sel_view_year}",
                            selected_inst=sel_view_inst,
                        )

                with q_tabs[4]:
                    _render_cv_quarter_summary_table(
                        df_q=df_filtered_saved,
                        quarter_code=f"All_{sel_view_year}",
                        key_suffix=f"cv_all_q_{sel_view_year}",
                        selected_inst=sel_view_inst,
                    )
