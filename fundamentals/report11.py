"""v1.1 comparison report (Portuguese, for the user's review): v1.0 baseline vs v1.1."""
from __future__ import annotations

import html
import json
import math
from collections import Counter
from datetime import datetime
from typing import Dict, List, Optional

import pandas as pd

from .baseline import BASELINE_DIR, EXTERNAL_ROOT, freeze_manifest_path
from .config import OUT_DIR
from .report import CSS, _fmt, _stars, _table

ORDER = ("L1", "L2", "L3", "L4", "L5")
STEP_NAME = {"L1": "pipeline 1.1 (spec v1.0)", "L2": "+ TTM", "L3": "+ três estados e limites comprováveis",
             "L4": "+ harmonização H1–H3 e trava de liquidez", "L5": "+ modelos setoriais (= v1.1)"}


def _j(path):
    try:
        return json.loads(open(path, encoding="utf-8").read())
    except Exception:
        return None


def _e(x) -> str:
    return html.escape(str(x)) if x is not None else "—"


def _kind_badge(k):
    color = {"risk": "#f25f5c", "data": "#f2c14e", "history": "#9fd3ff"}.get(k, "#9aa5b1")
    label = {"risk": "risco comprovado", "data": "ausência de dado", "history": "histórico curto"}.get(k, k)
    return f'<span class="badge" style="color:{color}">{label}</span>'


def _rate_df(rows, extra=()):
    if not rows:
        return pd.DataFrame()
    df = pd.DataFrame(rows)
    cols = ["rating"] + [c for c in extra if c in df.columns] + ["companies", "n", "events", "rate", "wilson_lo", "wilson_hi", "boot_lo", "boot_hi"]
    df = df[[c for c in cols if c in df.columns]].copy()
    for c in ("rate", "wilson_lo", "wilson_hi", "boot_lo", "boot_hi"):
        if c in df:
            df[c] = df[c].map(lambda x: _fmt(x, pct=True))
    df = df.rename(columns={"rating": "estrela", "companies": "empresas", "n": "avaliações", "events": "eventos", "rate": "taxa",
                            "wilson_lo": "Wilson inf.", "wilson_hi": "Wilson sup.", "boot_lo": "bootstrap inf.", "boot_hi": "bootstrap sup."})
    return df


def _fdic(fd) -> str:
    return "; ".join(f"{_e(x.get('name'))}: CET1 {_fmt(x.get('cet1'), pct=True)}" for x in (fd or [])[:2])


def write() -> str:
    snap = _j(OUT_DIR / "snapshot_v11.json") or {"companies": {}}
    v10 = _j(BASELINE_DIR / "v1.0" / ".cache" / "fundamentals" / "out" / "snapshot.json") or {"companies": {}}
    cal = _j(OUT_DIR / "results_v11_cal.json") or {}
    rep = _j(OUT_DIR / "results_v11_rep.json") or {}
    banks = _j(OUT_DIR / "results_v11_banks.json") or {}
    pros = _j(OUT_DIR / "results_v11_prospective.json") or {}
    sc = _j(OUT_DIR / "selfcheck_v11.json") or {}
    fz = _j(freeze_manifest_path("v1.1")) or {}
    bman = _j(BASELINE_DIR / "v1.0" / "manifest.json") or {}
    notes = _j(OUT_DIR / "v11_notes.json") or {}
    comps = snap["companies"]
    H: List[str] = [f"<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'><title>Fundamentals v1.1 × v1.0</title><style>{CSS}</style></head><body><main>"]
    H.append("<h1>Fundamentals v1.1 × v1.0 — relatório comparativo</h1>")
    H.append(f"<p class='muted'>Gerado em {datetime.now():%d/%m/%Y %H:%M}. Desenvolvimento local; sem integração com o dashboard, sem push e sem produção.</p>")

    # ---------------- 1. executive summary
    H.append("<h2>1. Resumo</h2>")
    for p in notes.get("summary", []):
        H.append(f"<p>{p}</p>")
    # KPIs
    def dist(ver):
        c = Counter()
        for r in comps.values():
            x = r["versions"].get(ver, {}) if ver != "v1.0" else None
            rr = (v10["companies"].get(r["ticker"], {}).get("rating") if ver == "v1.0" else x.get("rating"))
            c[str(rr)] += 1
        return c
    dv10, dv11 = dist("v1.0"), dist("L5")
    H.append("<div class='grid'>")
    for s in ("5", "4", "3", "2", "1", "N/A"):
        H.append(f"<div class='card'><div class='muted small'>{s}{'★' if s != 'N/A' else ''}</div><div class='kpi'>{dv10.get(s, 0)} → {dv11.get(s, 0)}</div><div class='small muted'>v1.0 → v1.1</div></div>")
    disp = Counter(("Indeterminada" if "Indeterminate" in str(r["versions"]["L5"].get("display")) else
                    "limitada por dados" if "data-limited" in str(r["versions"]["L5"].get("display")) else
                    "determinada" if r["versions"]["L5"].get("display") else "sem nota") for r in comps.values())
    H.append(f"<div class='card'><div class='muted small'>situação v1.1</div><div class='small'>" + "<br>".join(f"{k}: {v}" for k, v in disp.items()) + "</div></div>")
    H.append("</div>")

    # ---------------- 2. baseline
    H.append("<h2>2. Baseline v1.0 preservado</h2>")
    meta = bman.get("meta", {})
    H.append(f"<div class='card'><p>Manifesto SHA-256 <code>{_e(meta.get('manifest_sha256'))}</code> · {meta.get('files')} arquivos · {round((meta.get('bytes') or 0) / 1e9, 2)} GB.</p>"
             "<ul><li>git: commit local + tag <code>fundamentals-v1.0-poc</code> (código e especificações)</li>"
             "<li>git: branch local órfã <code>baseline/fundamentals-v1.0</code> + tag <code>fundamentals-v1.0-results</code> (saídas, backtests, caches do IF.data, manifesto), gravados byte a byte</li>"
             f"<li>fora do projeto: <code>{_e(EXTERNAL_ROOT / 'fundamentals-v1.0')}</code> (código, artefatos e os dados brutos de entrada, 3,4 GB)</li>"
             "<li>cópia de trabalho: <code>.cache/fundamentals/baseline/v1.0/</code></li></ul>"
             f"<p>Verificação: {_e(notes.get('baseline_verify'))}</p></div>")

    # ---------------- 3. changes
    H.append("<h2>3. O que mudou (por ponto do pedido)</h2>")
    for item in notes.get("changes", []):
        H.append(f"<div class='card'><h3>{item['title']}</h3>{item['html']}</div>")

    # ---------------- 4. classifications of all assets
    H.append("<h2>4. Classificações de todos os ativos</h2>")
    H.append("<p class='small muted'>v1.0 = foto arquivada da PoC. L1–L5 = escada de atribuição (cada etapa acrescenta um bloco de mudanças). "
             "Exibição v1.1: estrela conservadora; 'limitada por dados' quando a estrela máxima é 1★ maior; 'Indeterminada' quando a diferença é ≥ 2★ e vem só de falta de dado. "
             "Filtros usariam sempre a estrela conservadora.</p>")
    rows = []
    for t, r in sorted(comps.items(), key=lambda kv: (kv[1]["market"], kv[0])):
        if r.get("base_model") == "not_company":
            continue
        v = r["versions"]
        a = v10["companies"].get(t, {}).get("rating")
        l5 = v.get("L5", {})
        lim = l5.get("limiters") or []
        rows.append("<tr>" + f"<td>{_e(t)}</td><td class='small'>{_e(r.get('name'))[:28]}</td><td class='small'>{_e(l5.get('model') or r.get('base_model'))}</td>"
                    + f"<td>{_stars(a)}</td>" + "".join(f"<td>{_stars(v.get(n, {}).get('rating'))}</td>" for n in ORDER)
                    + f"<td class='small'>{_e(l5.get('display') or l5.get('na_reason'))}</td><td class='small'>{_e(l5.get('confidence'))}</td>"
                    + "<td class='small'>" + "<br>".join(f"{_kind_badge(x['kind'])} {_e(x['reason'])[:90]}" for x in lim[:4]) + "</td></tr>")
    H.append("<details open><summary>Tabela completa</summary><table><tr><th>ticker</th><th>nome</th><th>modelo v1.1</th><th>v1.0</th>"
             + "".join(f"<th>{n}</th>" for n in ORDER) + "<th>exibição v1.1</th><th>confiança</th><th>limitadores (v1.1)</th></tr>" + "".join(rows) + "</table></details>")

    # ---------------- 5. star changes
    H.append("<h2>5. Mudanças de estrela v1.0 → v1.1 e em que etapa ocorreram</h2>")
    ch = []
    for t, r in sorted(comps.items()):
        if r.get("base_model") == "not_company":
            continue
        a = v10["companies"].get(t, {}).get("rating")
        v = r["versions"]
        b = v.get("L5", {}).get("rating")
        if str(a) == str(b):
            continue
        seq = [str(a)] + [str(v.get(n, {}).get("rating")) for n in ORDER]
        steps = [ORDER[i] for i in range(len(ORDER)) if seq[i] != seq[i + 1]]
        reason = "; ".join(f"{_e(x['reason'])[:80]} ({x['kind']})" for x in (v.get("L5", {}).get("limiters") or [])[:3]) or _e(v.get("L5", {}).get("na_reason"))
        ch.append(f"<tr><td>{_e(t)}</td><td>{_stars(a)}</td><td>{_stars(b)}</td><td class='small'>{', '.join(f'{s} ({STEP_NAME[s]})' for s in steps)}</td><td class='small'>{reason}</td></tr>")
    H.append(f"<p>{len(ch)} ativos mudaram de classificação.</p><table><tr><th>ticker</th><th>v1.0</th><th>v1.1</th><th>etapa(s)</th><th>motivo na v1.1</th></tr>{''.join(ch)}</table>")
    for p in notes.get("changes_comments", []):
        H.append(f"<p class='small'>{p}</p>")

    # ---------------- 6. quality indicators
    H.append("<h2>6. Indicadores de qualidade</h2>")
    conf = Counter(str(r["versions"]["L5"].get("confidence")) for r in comps.values() if isinstance(r["versions"]["L5"].get("rating"), int))
    H.append("<p>Confiança v1.1 (empresas com nota): " + ", ".join(f"{k}: {v}" for k, v in conf.items()) + "</p>")
    ttm_req = sum(1 for r in comps.values() if r["versions"]["L5"].get("ttm_required"))
    ttm_ok = sum(1 for r in comps.values() if r["versions"]["L5"].get("ttm_required") and r["versions"]["L5"].get("ttm_available"))
    H.append(f"<p>TTM exigido em {ttm_req} empresas; completo em {ttm_ok}.</p>")
    capr = []
    for t, r in comps.items():
        l5 = r["versions"].get("L5", {})
        if l5.get("model") != "bank":
            continue
        rg = l5.get("regulatory") or {}
        cu = rg.get("capital_used") or l5.get("capital") or {}
        cc = rg.get("capital_context") or l5.get("capital_context") or {}
        fd = rg.get("fdic_context") or []
        capr.append(f"<tr><td>{_e(t)}</td><td>{_e((cu or cc).get('source'))}</td><td>{_e((cu or cc).get('entity_consistency') or ('consistent' if cu else 'absent'))}</td>"
                    f"<td class='num'>{_fmt((cu or cc).get('cet1'), pct=True)}</td><td class='num'>{_fmt((cu or cc).get('requirement'), pct=True)}</td>"
                    f"<td class='small'>{_e((cu or cc).get('requirement_basis'))}</td><td class='small'>{_fdic(fd)}</td>"
                    f"<td>{_stars(l5.get('rating'))}</td></tr>")
    H.append("<h3>Auditoria de capital regulatório (ajuste 2)</h3><table><tr><th>banco</th><th>fonte do indicador</th><th>consistência</th><th>CET1</th><th>exigência</th><th>base da exigência</th><th>contexto FDIC (subsidiária)</th><th>v1.1</th></tr>" + "".join(capr) + "</table>")
    integ = [(t, x) for t, r in comps.items() for x in (r["versions"].get("L5", {}).get("integrity") or [])]
    H.append(f"<h3>Checagens de integridade ({len(integ)})</h3>")
    if integ:
        H.append("<table><tr><th>ticker</th><th>AF</th><th>campo</th><th>valor</th><th>limite/referência</th><th>nota</th></tr>" + "".join(
            f"<tr><td>{_e(t)}</td><td>{_e(x.get('fy'))}</td><td>{_e(x.get('field'))}</td><td class='num'>{_fmt((x.get('value') or 0) / 1e6, d=0)}</td><td class='num'>{_fmt((x.get('bound') or 0) / 1e6, d=0)}</td><td class='small'>{_e(x.get('note'))}</td></tr>"
            for t, x in integ[:60]) + "</table><p class='small muted'>Valores em milhões da moeda de reporte. Nenhum valor reportado foi alterado.</p>")
    cash = []
    for t, r in comps.items():
        l5 = r["versions"].get("L5", {})
        ys = l5.get("years") or []
        if not ys or not (l5.get("model") in ("rental", "homebuilder") or any(y.get("fleet_active") for y in ys)):
            continue
        y = ys[-1]
        cash.append(f"<tr><td>{_e(t)}</td><td>{_e(l5.get('model'))}</td><td>{_e(y.get('fy'))}</td>" + "".join(
            f"<td class='num'>{_fmt((y.get(k) or 0) / 1e6 if y.get(k) is not None else None, d=0)}</td>" for k in
            ("cfo_effective", "cfo_h", "cfo_pre", "capex_reported", "capex_fleet", "fcf_effective", "fcf_maintenance", "fcf_pre_inventory", "growth_capex_est")) + "</tr>")
    H.append("<h3>Caixa efetivo × ajustado nos setoriais (ajuste 3; último AF, milhões)</h3><table><tr><th>ticker</th><th>modelo</th><th>AF</th><th>CFO efetivo</th><th>CFO_h (frota)</th><th>CFO_pré (estoque)</th><th>capex reportado</th><th>capex de frota</th><th>FCF efetivo</th><th>FCF de manutenção</th><th>FCF pré-estoque</th><th>capex de crescimento est.</th></tr>" + "".join(cash) + "</table>")

    # ---------------- 7. validation
    def stage(res, title, label):
        if not res:
            H.append(f"<h2>{title}</h2><p class='muted'>Não executado.</p>")
            return
        H.append(f"<h2>{title}</h2><p class='small'>{label} · {res.get('companies')} empresas ({res.get('companies_by_country')}), {res.get('rows')} linhas (todas as etapas e trilhas).</p>")
        H.append("<h3>Escada de atribuição (trilha PIT)</h3>")
        lad = pd.DataFrame(res.get("ladder", []))
        if len(lad):
            keep = [c for c in ["spec", "rated", "na", "determined", "indeterminate", "event_monotone", "event_1", "event_2", "event_3", "event_4", "event_5",
                                "adverse_monotone", "adverse_1", "adverse_2", "adverse_3", "adverse_4", "adverse_5", "spearman"] if c in lad.columns]
            lad = lad[keep]
            for c in lad.columns:
                if c.startswith(("event_", "adverse_")) and not c.endswith("monotone"):
                    lad[c] = lad[c].map(lambda x: _fmt(x, pct=True))
            H.append(_table(lad))
        H.append(f"<p class='small'>L0 (v1.0 arquivada, pipeline 1.0): E_v1.0 monotônico = {res.get('L0_monotone')}; Spearman {_fmt((res.get('L0_spearman') or {}).get('rho'), d=3)}.</p>")
        H.append(_table(_rate_df(res.get("L0_event"))))
        for spec in ("L1", "L5"):
            t = res.get("tables", {}).get(spec, {})
            H.append(f"<h3>{spec} — E_v1.0 (métrica original)</h3>" + _table(_rate_df(t.get("event"))))
            H.append(f"<h3>{spec} — evento adverso relevante (desfecho primário v1.1)</h3>" + _table(_rate_df(t.get("adverse"))))
        sp = res.get("spearman", {})
        H.append("<p>Spearman (S_inf × ROIC dos 5 anos seguintes): " + "; ".join(f"{k}: ρ={_fmt(v.get('rho'), d=3)} IC [{_fmt((v.get('ci') or [None, None])[0], d=3)}, {_fmt((v.get('ci') or [None, None])[1], d=3)}] n={v.get('n')}" for k, v in sp.items()) + "</p>")
        H.append("<p>Estabilidade (±1★ ano a ano): " + "; ".join(f"{k}: {_fmt(v.get('within_one_star'), pct=True)} (n={v.get('n')})" for k, v in (res.get('stability') or {}).items()) + "</p>")
        H.append(f"<p>PIT × REV (L5, mesma estrela): {_fmt(res.get('pit_rev_same_star'), pct=True)}; avaliações com lacuna PIT: {_fmt(res.get('pit_gaps_share'), pct=True)}. "
                 f"Diferença mínima detectável 5★ × 4★ (80% de poder): {_fmt(res.get('power_mdd_5v4'), pct=True)}.</p>")
        H.append("<h3>Recortes (L5)</h3>")
        for by, t in (res.get("cuts") or {}).items():
            H.append(f"<details><summary>por {by}</summary>")
            for oc, rows_ in t.items():
                H.append(f"<p class='small muted'>{oc}</p>" + _table(_rate_df(rows_, extra=(by,))))
            H.append("</details>")
        H.append("<h3>Eventos por família e severidade (L5)</h3>")
        fam = res.get("families") or {}
        if fam:
            fd = pd.DataFrame(fam).T.reset_index().rename(columns={"index": "país estrela"})
            for c in fd.columns:
                if c not in ("país estrela", "n"):
                    fd[c] = fd[c].map(lambda x: _fmt(x, pct=True))
            H.append(_table(fd))
        H.append("<h3>Paridade: logística com erro-padrão por cluster e teste de equivalência (margem de razão de chances 0,67–1,5)</h3>")
        for k, lg in (res.get("logit") or {}).items():
            if "coef" not in lg:
                continue
            cf = pd.DataFrame(lg["coef"]).T.reset_index().rename(columns={"index": "termo"})
            for c in ("b", "se_cluster", "odds_ratio"):
                cf[c] = cf[c].map(lambda x: _fmt(x, d=3))
            cf["p"] = cf["p"].map(lambda x: _fmt(x, d=4))
            tu = lg.get("tost_US", {})
            H.append(f"<details><summary>{k} (n={lg['n']}, empresas={lg['companies']}) — EUA: OR {_fmt(tu.get('or'), d=2)}, IC90 [{_fmt((tu.get('or_ci90') or [None,None])[0], d=2)}, {_fmt((tu.get('or_ci90') or [None,None])[1], d=2)}], equivalente = {tu.get('equivalent')}</summary>" + _table(cf)
                     + "<p class='small'>" + "; ".join(f"{m}: OR {_fmt(x['or'], d=2)} equivalente={x['equivalent']}" for m, x in (lg.get('tost_models') or {}).items()) + "</p></details>")
        H.append("<h3>Decomposição da diferença BR − EUA (composição × resíduo)</h3>")
        for oc, dcp in (res.get("decomposition") or {}).items():
            if dcp:
                H.append(f"<p>{oc}: diferença {_fmt(dcp.get('gap_br_minus_us'), pct=True)} (IC {_fmt((dcp.get('ci_gap') or [None,None])[0], pct=True)} a {_fmt((dcp.get('ci_gap') or [None,None])[1], pct=True)}); "
                         f"explicada pela composição (modelo, setor, porte, ano) {_fmt(dcp.get('explained_by_composition'), pct=True)}; resíduo {_fmt(dcp.get('residual'), pct=True)} (IC {_fmt((dcp.get('ci_residual') or [None,None])[0], pct=True)} a {_fmt((dcp.get('ci_residual') or [None,None])[1], pct=True)}).</p>")
        H.append("<h3>Amostras restritas (paridade)</h3>")
        for k, t in (res.get("parity_restricted") or {}).items():
            H.append(f"<details><summary>{k}</summary>" + _table(_rate_df(t.get("adverse"), extra=("country",))) + "</details>")
        if res.get("adoption"):
            H.append("<h3>Regra de adoção (§4.4)</h3>")
            for k, a in res["adoption"].items():
                H.append(f"<div class='card'><b>{k}</b>: adotado = <span class='{'ok' if a.get('adopted') else 'bad'}'>{a.get('adopted')}</span>; critérios {a.get('criteria')}; Spearman {_fmt(a.get('spearman_old'), d=3)} → {_fmt(a.get('spearman_new'), d=3)}<br>"
                         + "<br>".join(f"{sc_}: n={x.get('n_new')} (empresas {x.get('companies')}), monotônico {x.get('monotone_old')} → {x.get('monotone_new')}, taxas {x.get('rates_old')} → {x.get('rates_new')}"
                                       + (f", detecção de liquidez {_fmt(x.get('liquidity_detection_old'), pct=True)} → {_fmt(x.get('liquidity_detection_new'), pct=True)} ({len(x.get('liquidity_cases') or [])} casos)" if 'liquidity_detection_new' in x else '')
                                       for sc_, x in a.items() if isinstance(x, dict)) + "</div>")

    stage(cal, "7. Calibração (D 2012–2015) — diagnóstico usado no desenvolvimento", "Janela de calibração; a única consultada antes do congelamento")
    # ---------------- 8. freeze
    H.append("<h2>8. Congelamento e pré-registro</h2>")
    if fz:
        H.append(f"<div class='card'><p>Congelado em {_e(fz.get('frozen_at'))} · spec <code>{_e(fz.get('spec_sha256'))[:16]}</code> · código <code>{_e(fz.get('code_sha256'))[:16]}</code> · commit local e tag <code>fundamentals-v1.1</code>, antes do deslacre.</p>"
                 "<table><tr><th>critério</th><th>regra pré-registrada</th></tr>" + "".join(f"<tr><td>{_e(k)}</td><td class='small'>{_e(v)}</td></tr>" for k, v in (fz.get("criteria") or {}).items()) + "</table></div>")
    stage(rep, "9. Replicação na amostra já vista (D 2019–2022) — NÃO é avaliação fora da amostra", "As mudanças da v1.1 foram motivadas por resultados desta janela")
    if rep.get("criteria_eval"):
        H.append("<h3>Critérios pré-registrados × resultado (replicação)</h3><table><tr><th>critério</th><th>resultado</th><th>atendido</th></tr>" + "".join(
            f"<tr><td>{_e(k)}</td><td class='small'>{_e(v.get('value'))}</td><td class='{'ok' if v.get('pass') else 'bad'}'>{v.get('pass')}</td></tr>" for k, v in rep["criteria_eval"].items()) + "</table>")
    stage(banks, "10. Grupo nunca avaliado: holdings bancárias dos EUA (D 2015–2022)", "Modelo de bancos com capital consolidado da holding (SEC, sem dimensão) e exigência 4,5% + 2,5%")
    H.append("<h2>11. Validação prospectiva registrada</h2>")
    if pros:
        H.append(f"<p>Foto PIT de {pros.get('companies')} empresas com dados entregues até {_e(pros.get('D'))}, gravada com hash <code>{_e(pros.get('sha256'))[:16]}</code> nas cópias permanentes. "
                 f"Leituras previstas: {_e(pros.get('readings'))}. Distribuição v1.1: {_e(pros.get('distribution'))}.</p>")
    # ---------------- 12. property tests
    H.append("<h2>12. Testes de propriedade (selfcheck v1.1, especificação L5)</h2>")
    if sc:
        tr = []
        for k in ("G1", "G2", "G2-tag", "G2-pres", "G3", "G4", "gates"):
            x = sc.get(k, {})
            tr.append(f"<tr><td>{k}</td><td class='num'>{x.get('tests')}</td><td class='num {'ok' if not x.get('violations') else 'bad'}'>{len(x.get('violations') or [])}</td><td class='num'>{len(x.get('limit_cases') or [])}</td>"
                      f"<td class='small'>{_e('; '.join(str(v) for v in (x.get('violations') or [])[:4]))[:400]}</td></tr>")
        H.append("<table><tr><th>teste</th><th>testes</th><th>violações</th><th>casos-limite</th><th>exemplos</th></tr>" + "".join(tr) + "</table>")
        H.append("<p>" + "; ".join(f"{k}: {_e(sc.get(k, {}).get('ok'))}" for k in ("G5_rating_le_max", "partial_capital_never_scored", "synthetic_cash", "seal_guard", "determinism", "no_price_modules", "anchors_monotone")) +
                 f"; valores de referência (A§8): {_e((sc.get('golden') or {}).get('all_ok'))}</p>")
    for p in notes.get("selfcheck_comments", []):
        H.append(f"<p class='small'>{p}</p>")
    # ---------------- 13. limitations
    H.append("<h2>13. Limitações remanescentes e desvios do plano</h2><ul>" + "".join(f"<li>{x}</li>" for x in notes.get("limitations", [])) + "</ul>")
    H.append("</main></body></html>")
    path = OUT_DIR / "report_v11.html"
    path.write_text("\n".join(H), encoding="utf-8")
    return str(path)
