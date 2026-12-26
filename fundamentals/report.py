"""HTML report of the proof of concept (Portuguese; for the user's review)."""
from __future__ import annotations

import html
import json
import math
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from . import backtest as BT
from .config import OUT_DIR, WORK_DIR, methodology, spec_hashes

CSS = """
body{font-family:Inter,Segoe UI,Arial,sans-serif;margin:0;background:#0f1419;color:#e6e9ee;line-height:1.5}
main{max-width:1280px;margin:0 auto;padding:28px}
h1{font-size:1.8rem;margin:0 0 4px} h2{font-size:1.3rem;margin:34px 0 10px;border-bottom:1px solid #2a3340;padding-bottom:6px}
h3{font-size:1.05rem;margin:22px 0 8px;color:#9fd3ff}
p,li{font-size:.95rem} .muted{color:#9aa5b1} .small{font-size:.82rem}
table{border-collapse:collapse;width:100%;margin:8px 0 16px;font-size:.84rem}
th,td{border-bottom:1px solid #222b36;padding:5px 7px;text-align:left;vertical-align:top}
th{background:#17202a;position:sticky;top:0} tr:hover td{background:#141c25}
.num{text-align:right;font-variant-numeric:tabular-nums}
.badge{display:inline-block;padding:1px 7px;border-radius:9px;font-size:.78rem;background:#243140}
.s5{color:#3ddc97}.s4{color:#9be36c}.s3{color:#f2c14e}.s2{color:#f28c4e}.s1{color:#f25f5c}.na{color:#9aa5b1}
.ok{color:#3ddc97}.bad{color:#f25f5c}.warn{color:#f2c14e}
.card{background:#151d26;border:1px solid #233040;border-radius:8px;padding:12px 16px;margin:10px 0}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:10px}
.kpi{font-size:1.5rem;font-weight:600}
details summary{cursor:pointer;color:#9fd3ff}
"""


def _fmt(x, pct=False, d=1):
    if x is None or (isinstance(x, float) and (math.isnan(x))):
        return "—"
    if isinstance(x, str):
        return html.escape(x)
    if isinstance(x, float) and math.isinf(x):
        return "∞" if x > 0 else "−∞"
    if pct:
        return f"{100 * x:.{d}f}%"
    if isinstance(x, (int, np.integer)):
        return str(x)
    return f"{x:.{d}f}"


def _stars(r):
    if isinstance(r, (int, np.integer)):
        return f'<span class="s{r}">{"★" * int(r)}{"☆" * (5 - int(r))}</span>'
    return f'<span class="na">{html.escape(str(r))}</span>'


def _table(df: pd.DataFrame, pct_cols=(), num_cols=(), d=1) -> str:
    if df is None or len(df) == 0:
        return '<p class="muted">Sem dados.</p>'
    out = ["<table><tr>" + "".join(f"<th>{html.escape(str(c))}</th>" for c in df.columns) + "</tr>"]
    for _, r in df.iterrows():
        cells = []
        for c in df.columns:
            v = r[c]
            cls = ' class="num"' if (c in pct_cols or c in num_cols or isinstance(v, (int, float, np.integer, np.floating))) else ""
            cells.append(f"<td{cls}>{_fmt(v, pct=c in pct_cols, d=d) if not str(c).startswith('_html') else v}</td>")
        out.append("<tr>" + "".join(cells) + "</tr>")
    out.append("</table>")
    return "".join(out)


def _load(name):
    p = OUT_DIR / name
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None


def validation_section(df: pd.DataFrame, label: str) -> str:
    V = methodology()["validation"]
    out = [f"<h3>{label}</h3>"]
    if df is None or df.empty:
        return out[0] + '<p class="muted">Backtest indisponível.</p>'
    n_comp = df["id"].nunique()
    out.append(f'<p class="small muted">{n_comp} empresas · {len(df)} avaliações (empresa × data × trilha).</p>')
    sets = [("Calibração (diagnóstico)", tuple(V["calibration"]["events_D"]), tuple(V["calibration"]["roic5_D"])),
            ("Teste", tuple(V["test"]["events_D"]), tuple(V["test"]["roic5_D"]))]
    for setname, ev_years, roic_years in sets:
        out.append(f"<h4>{setname}: eventos D ∈ {ev_years[0]}–{ev_years[1]}; ROIC futuro D ∈ {roic_years[0]}–{roic_years[1]}</h4>")
        rows = []
        for track in ("pit", "rev"):
            t = BT.event_table(df, ev_years, track)
            for _, r in t.iterrows():
                rows.append({"Trilha": track.upper(), "Estrelas": int(r["rating"]), "N": int(r["n"]), "Eventos": int(r["events"]),
                             "Taxa": r["rate"], "IC95 baixo": r["ci_lo"], "IC95 alto": r["ci_hi"]})
        t = pd.DataFrame(rows)
        out.append(_table(t, pct_cols=("Taxa", "IC95 baixo", "IC95 alto")))
        for track in ("pit", "rev"):
            sp = BT.spearman(df, roic_years, track)
            if sp.get("rho") is not None:
                med = ", ".join(f"{k}★ {100 * v:.1f}%" for k, v in sorted(sp["median_future_roic_by_star"].items()))
                out.append(f'<p class="small"><b>{track.upper()}</b> · Spearman (S_inf × mediana do ROIC dos 5 anos seguintes) = '
                           f'{sp["rho"]:.3f} (n={sp["n"]}, p={sp["p"]:.2g}) · mediana do ROIC futuro por estrela: {med}</p>')
        # success criteria (PIT, test set)
        if setname == "Teste":
            t_pit = BT.event_table(df, ev_years, "pit")
            rates = t_pit.sort_values("rating")["rate"].tolist()
            mono = all(a >= b for a, b in zip(rates, rates[1:])) if rates else False
            r5 = t_pit[t_pit["rating"] == 5]["rate"].iloc[0] if (t_pit["rating"] == 5).any() else float("nan")
            tr = BT.transitions(df[df["D"].between(*ev_years)], "pit")
            sp = BT.spearman(df, roic_years, "pit")
            med = sp.get("median_future_roic_by_star", {})
            mono_roic = all(med[a] <= med[b] for a, b in zip(sorted(med), sorted(med)[1:])) if med else False
            crit = [("Taxa de eventos monotônica (5★ < 4★ < … < 1★)", mono),
                    (f"Eventos em 5★ < {100 * V['success']['event_rate_5star_max']:.0f}% em 3 anos (obs.: {_fmt(r5, True)})",
                     (r5 < V["success"]["event_rate_5star_max"]) if not math.isnan(r5) else False),
                    ("ROIC futuro mediano monotônico por estrela", mono_roic),
                    (f"≥ 75% mudam no máximo ±1★ por ano (obs.: {_fmt(tr.get('within_one_star'), True)})",
                     (tr.get("within_one_star") or 0) >= V["success"]["stability_within_one_star"])]
            out.append("<div class='card'><b>Critérios de sucesso pré-registrados (trilha PIT, conjunto de teste)</b><ul>" +
                       "".join(f"<li class='{'ok' if ok else 'bad'}'>{'✔' if ok else '✘'} {html.escape(txt)}</li>" for txt, ok in crit) +
                       "</ul></div>")
    # parity by country / model (PIT, test)
    ev_years = tuple(V["test"]["events_D"])
    for by, title in (("country", "país"), ("model", "modelo")):
        t = BT.event_table(df, ev_years, "pit", by=by)
        if len(t):
            t = t.rename(columns={"rating": "Estrelas", by: title.capitalize(), "n": "N", "events": "Eventos", "rate": "Taxa",
                                  "ci_lo": "IC95 baixo", "ci_hi": "IC95 alto"})
            out.append(f"<p class='small'><b>Paridade por {title}</b> (PIT, teste)</p>" + _table(t, pct_cols=("Taxa", "IC95 baixo", "IC95 alto")))
    lg = BT.logistic(df, ev_years, "pit")
    if lg.get("coef"):
        t = pd.DataFrame([{"Variável": k, "Coef.": v["b"], "Erro-padrão": v["se"], "p": v["p"]} for k, v in lg["coef"].items()])
        out.append(f"<p class='small'><b>Regressão logística</b> evento ~ estrelas + país + modelo (PIT, teste, n={lg['n']})</p>" + _table(t, d=3))
    km = BT.kaplan_meier(df, tuple(V["test"]["survival_D"]), "pit")
    if km:
        t = pd.DataFrame([{"Estrelas": k, "N": v["n"], "Sobrevivência sem evento (3 anos)": v["survival_3y"]} for k, v in sorted(km.items())])
        out.append("<p class='small'><b>Sobrevivência (secundário)</b>, D ∈ 2019–2025 com censura</p>" + _table(t, pct_cols=("Sobrevivência sem evento (3 anos)",)))
    # PIT vs REV agreement
    p = df[df.track == "pit"][["id", "D", "rating"]].merge(df[df.track == "rev"][["id", "D", "rating"]], on=["id", "D"], suffixes=("_pit", "_rev"))
    both = p[p["rating_pit"].apply(lambda x: isinstance(x, (int, np.integer))) & p["rating_rev"].apply(lambda x: isinstance(x, (int, np.integer)))]
    if len(both):
        same = float((both["rating_pit"] == both["rating_rev"]).mean())
        gaps = int(df[df.track == "pit"]["pit_gaps"].gt(0).sum())
        out.append(f"<p class='small'>PIT × REV: mesma estrela em {100 * same:.1f}% das avaliações comparáveis; "
                   f"{gaps} avaliações PIT tiveram anos excluídos por versão original indisponível (lacuna PIT).</p>")
    return "".join(out)


def build_report() -> str:
    snap = _load("snapshot.json") or {"companies": {}}
    sc = _load("selfcheck.json") or {}
    sens = _load("sensitivity.json") or {}
    red = _load("redundancy.json") or {}
    pim = _load("pim_inflation.json") or {}
    lam = _load("lambda_empirical.json") or {}
    rst = _load("restatements.json") or {}
    rad = _load("rad_probe.json") or []
    bt_br = pd.read_pickle(WORK_DIR / "bt_br.pkl") if (WORK_DIR / "bt_br.pkl").exists() else pd.DataFrame()
    bt_us = pd.read_pickle(WORK_DIR / "bt_us.pkl") if (WORK_DIR / "bt_us.pkl").exists() else pd.DataFrame()
    bt_all = pd.concat([bt_br, bt_us], ignore_index=True) if len(bt_br) or len(bt_us) else pd.DataFrame()
    comps = snap["companies"]
    M = methodology()
    h = [f"<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'><title>Fundamentals — relatório da prova de conceito</title><style>{CSS}</style></head><body><main>"]
    h.append("<h1>Fundamentals — relatório da prova de conceito</h1>")
    h.append(f"<p class='muted small'>Gerado em {datetime.now():%d/%m/%Y %H:%M} · metodologia v{M['version']} congelada em {M['frozen_on']} · "
             f"hashes {html.escape(json.dumps(spec_hashes()))} · ambiente de desenvolvimento (branch feat/fundamentals) · "
             f"<b>não integrado ao dashboard e não publicado</b>.</p>")
    rated = [r for r in comps.values() if isinstance(r.get("rating"), int)]
    from collections import Counter
    dist = Counter(r["rating"] for r in rated)
    na = [r for r in comps.values() if r.get("rating") == "N/A"]
    nc = [r for r in comps.values() if r.get("rating") == "—"]
    h.append("<div class='grid'>" + "".join(f"<div class='card'><div class='muted small'>{k}</div><div class='kpi'>{v}</div></div>" for k, v in [
        ("Ativos no universo", len(comps)), ("Empresas com nota", len(rated)), ("N/A (empresas)", len(na)), ("Não empresas (—)", len(nc)),
        ("5★ / 4★ / 3★ / 2★ / 1★", " / ".join(str(dist.get(s, 0)) for s in (5, 4, 3, 2, 1)))]) + "</div>")
    # ------------------------------------------------ ratings table
    h.append("<h2>1. Classificação de todos os ativos (visão atual, inclui reapresentações)</h2>")
    h.append("<p class='small muted'>S_inf define a estrela (lacunas no pior caso); S_sup é o melhor caso. ROIC/ROE em USD nominal pela PPC relativa. "
             "Travas são tetos (o pior vence). A visão atual usa os dados mais recentes; a validação histórica separa PIT de REV (seção 4).</p>")
    rows = []
    for t, r in sorted(comps.items(), key=lambda x: (x[1].get("market") or "", -(x[1]["rating"] if isinstance(x[1].get("rating"), int) else -1), x[0])):
        lvl = r.get("level_metric") or {}
        lvl_v = next(iter(lvl.values()), None) if lvl else None
        dims = r.get("dimensions") or {}
        rows.append({"Ticker": t, "Nome": r.get("name"), "Mercado": r.get("market"), "Modelo": (r.get("model") or "") + (f"/{r.get('variant')}" if r.get("variant") else ""),
                     "_html Nota": _stars(r.get("rating")), "S_inf": r.get("s_inf"), "S_sup": r.get("s_sup"), "Cobertura": r.get("coverage"),
                     "Confiança": r.get("confidence"), "ROIC/ROE (USD)": lvl_v,
                     "D1": (dims.get("D1") or {}).get("inf"), "D2": (dims.get("D2") or {}).get("inf"), "D3": (dims.get("D3") or {}).get("inf"),
                     "D4": (dims.get("D4") or {}).get("inf"), "D5": (dims.get("D5") or {}).get("inf"),
                     "Travas / motivo": "; ".join(r.get("caps") or []) if r.get("caps") else (r.get("na_reason") or "")})
    df = pd.DataFrame(rows)
    h.append(_table(df, pct_cols=("Cobertura", "ROIC/ROE (USD)")))
    # ------------------------------------------------ indicators
    h.append("<h2>2. Indicadores utilizados (metodologia v1.0)</h2>")
    for mname, spec in M["models"].items():
        if "dimensions" not in spec:
            continue
        h.append(f"<h3>Modelo {mname}</h3><ul>")
        anchors = dict(spec.get("anchors", {}))
        if spec.get("anchors_inherit"):
            anchors = {**M["models"][spec["anchors_inherit"]]["anchors"], **anchors}
        for d, x in spec["dimensions"].items():
            parts = []
            for ind, w in x["indicators"].items():
                a = anchors.get(ind) or (anchors.get("refinancing") if ind == "liquidity" else None)
                parts.append(f"<b>{ind}</b> ({w}) {html.escape(str(a)) if a else ''}")
            h.append(f"<li>{d} (peso {x['weight']}): " + "; ".join(parts) + "</li>")
        h.append("</ul>")
    h.append("<p class='small muted'>Definições completas, travas, requisitos e domínio: plano aprovado (§4–§7) e <code>fundamentals/methodology_v1.json</code>.</p>")
    # ------------------------------------------------ coverage
    h.append("<h2>3. Cobertura dos dados</h2>")
    from .analysis import coverage as cov_fn
    cov = cov_fn(snap)
    t = pd.DataFrame([{"Modelo": m, **c} for m, c in cov["ratings_by_model"].items()]).fillna(0)
    h.append("<p class='small'><b>Notas por modelo</b></p>" + _table(t))
    t = pd.DataFrame([{"Motivo do N/A": k, "Ativos": v} for k, v in sorted(cov["na_reasons"].items(), key=lambda x: -x[1])])
    h.append("<p class='small'><b>Motivos de N/A</b></p>" + _table(t))
    t = pd.DataFrame([{"Modelo:indicador": k, "Observado": v} for k, v in sorted(cov["indicator_observed_share"].items())])
    h.append("<details><summary>Cobertura por indicador (share observado; o restante é lacuna pontuada no pior caso)</summary>" + _table(t, pct_cols=("Observado",)) + "</details>")
    # ------------------------------------------------ validation
    h.append("<h2>4. Resultados históricos (validação point-in-time)</h2>")
    h.append("<p class='small muted'>Corte C = 31/12/2018. Calibração = diagnóstico (nada foi recalibrado). Eventos em 3 anos: ≥ 2 prejuízos, DL/EBITDA > 4,5x, corte total de dividendos, emissão > 20% do PL, recuperação judicial/falência (CVM) ou 8-K item 1.03 (SEC). "
             "PIT = valores como divulgados na época; REV = valores reapresentados (olha o futuro). Resultados usam os dados mais recentes nas duas trilhas.</p>")
    h.append(validation_section(bt_all, "Brasil + EUA"))
    h.append(validation_section(bt_br, "Brasil (CVM, inclui canceladas e em recuperação judicial)"))
    h.append(validation_section(bt_us, "EUA (SEC companyfacts.zip, inclui deslistadas)"))
    # ------------------------------------------------ sensitivity
    h.append("<h2>5. Testes de sensibilidade</h2>")
    if sens:
        w = sens.get("weights_dirichlet", {})
        lst = [("Pesos (Dirichlet, ±25%, 200 sorteios): média de empresas que mudam de estrela", w.get("mean_share_changed")),
               ("Pesos: percentil 95", w.get("p95_share_changed")),
               ("Âncoras −10%", (sens.get("anchors_minus_10pct") or {}).get("share_changed")),
               ("Âncoras +10%", (sens.get("anchors_plus_10pct") or {}).get("share_changed")),
               ("λ = 0 (sem piso)", (sens.get("lambda_0.0") or {}).get("share_changed")),
               ("λ = 0,33", (sens.get("lambda_0.33") or {}).get("share_changed")),
               ("λ = 0,67", (sens.get("lambda_0.67") or {}).get("share_changed")),
               ("Inflação: sem ajuste (nominal)", (sens.get("inflation_nominal") or {}).get("share_changed")),
               ("Inflação: Fisher real com âncoras reais", (sens.get("inflation_fisher_real_anchors") or {}).get("share_changed"))]
        h.append(_table(pd.DataFrame([{"Cenário": a, "Empresas que mudam de estrela": b} for a, b in lst]), pct_cols=("Empresas que mudam de estrela",)))
        h.append(f"<p class='small'>Mais sensíveis a pesos (fração dos sorteios em que mudam): {html.escape(str(w.get('most_sensitive')))}</p>")
        inf_nom = sens.get("inflation_nominal") or {}
        h.append(f"<p class='small'>Sem ajuste de inflação: mudanças por mercado {inf_nom.get('by_market')}, {inf_nom.get('upgrades')} sobem e {inf_nom.get('downgrades')} descem.</p>")
    # ------------------------------------------------ inflation & lambda
    h.append("<h2>6. Validação empírica: inflação e regularização do capital investido</h2>")
    if pim:
        h.append(f"<div class='card small'><b>Estoque perpétuo (custo corrente)</b>: {pim.get('n_obs')} observações de {pim.get('n_companies')} empresas. "
                 f"Viés de custo histórico ≈ {_fmt(pim.get('intercept'), True)} + φ·π, com φ = {_fmt(pim.get('phi'), d=2)} (erro-padrão {_fmt(pim.get('phi_se'), d=2)}). "
                 f"Viés mediano por mercado: {html.escape(str(pim.get('median_bias_by_market')))}; inflação média: {html.escape(str(pim.get('mean_pi_by_market')))}. "
                 f"Resíduo implícito BR × EUA (pp de ROIC): {html.escape(str(pim.get('implied_residual_BR_vs_US_pp')))}. "
                 f"{html.escape(pim.get('note', ''))}</div>")
        h.append("<p class='small'>Correção registrada nesta rodada: no plano afirmei que Fisher integral penalizaria o Brasil em relação à PPC. Na comparação entre países os dois são equivalentes: ambos removem o diferencial de inflação e diferem só no nível (âncoras nominais × reais). O resíduo relativo de ambos é −(1−φ)·Δπ; a escolha da PPC se justifica pela coerência com âncoras calibradas em USD nominal.</p>")
    if lam:
        t = pd.DataFrame([{"λ": k, "Piso ativo (share de anos)": v.get("floor_binds_share"), "Mediana |ΔROIC| ano a ano": v.get("median_abs_yoy_change"),
                           "Spearman 2013 × ROIC 2014–18": v.get("calibration_spearman_2013_vs_2014_18"), "n": v.get("n_pred")} for k, v in lam.items()])
        h.append(_table(t, pct_cols=("Piso ativo (share de anos)", "Mediana |ΔROIC| ano a ano"), d=3))
    # ------------------------------------------------ property tests
    h.append("<h2>7. Testes de propriedade (monotonicidade e integridade)</h2>")
    if sc:
        rows = []
        for k in ("G1", "G2", "G3", "gates"):
            v = sc.get(k, {})
            rows.append({"Teste": k, "Execuções": v.get("tests"), "Violações": len(v.get("violations", [])), "Casos-limite documentados": v.get("limit_cases")})
        h.append(_table(pd.DataFrame(rows)))
        h.append(f"<p class='small'>Sem módulo de preço: {_fmt(str(sc.get('no_price_modules', {}).get('ok')))} · âncoras monotônicas: {_fmt(str(sc.get('anchors_monotone', {}).get('ok')))} · "
                 f"determinismo: {_fmt(str(sc.get('determinism', {}).get('ok')))} · sem vazamento temporal (as-of 31/12/2019): {_fmt(str(sc.get('asof_no_leak', {}).get('ok')))} · "
                 f"valores de referência (§8): {_fmt(str((sc.get('golden') or {}).get('all_ok')))}.</p>")
        for k in ("G2", "G3"):
            vs = sc.get(k, {}).get("violations", [])
            if vs:
                h.append(f"<details><summary>Violações {k} ({len(vs)})</summary><pre class='small'>" + html.escape("\n".join(map(str, vs[:60]))) + "</pre></details>")
    # ------------------------------------------------ redundancy
    h.append("<h2>8. Redundância entre indicadores</h2>")
    if red:
        h.append(f"<p class='small'>Pares com |ρ de Spearman| > 0,8 (modelo Geral, n={red.get('n')}): {html.escape(str(red.get('pairs_above_0.8')))}</p>")
        loo = red.get("leave_one_out_share_changed", {})
        h.append(_table(pd.DataFrame([{"Indicador retirado": k, "Empresas que mudam de estrela": v} for k, v in loo.items()]), pct_cols=("Empresas que mudam de estrela",)))
    # ------------------------------------------------ restatements
    h.append("<h2>9. Viés de reapresentação</h2>")
    if rst:
        t = pd.DataFrame(rst.get("cvm_by_year", []))
        if len(t):
            t = t.rename(columns={"FILE_YEAR": "Ano DFP", "company_years": "Empresas-ano", "restated": "Com > 1 versão", "share": "Share",
                                  "lag_median_days": "Atraso mediano (dias)", "lag_p90_days": "Atraso p90 (dias)", "over_30_days": "> 30 dias"})
            h.append("<p class='small'><b>CVM</b>: versões por ano (o arquivo de demonstrações guarda só a versão final)</p>" + _table(t, pct_cols=("Share",)))
        h.append("<p class='small'><b>SEC</b> (empresas do dashboard): primeiro valor arquivado × último, por campo</p>" +
                 _table(pd.DataFrame([{"Campo": k, **v} for k, v in (rst.get("sec_first_vs_latest") or {}).items()]), pct_cols=("share",)))
    if rad:
        h.append(f"<p class='small'><b>Recuperação das versões originais (RAD/ENET)</b>: {html.escape(json.dumps(rad, default=str)[:800])}</p>")
    # ------------------------------------------------ CET1 investigation
    h.append("<h2>10. Investigação do CET1 dos bancos americanos</h2><ul class='small'>"
             "<li>FFIEC NIC (FR Y-9C): a página de download em lote recusa clientes automatizados (HTTP 403). Não houve tentativa de contornar o bloqueio.</li>"
             "<li>SEC companyfacts: JPM só tem o índice Nível 1 marcado em 2009; AXP sem índice recente. Fallback previsto (Nível 1 da SEC) também indisponível.</li>"
             "<li>SEC Financial Statement and Notes Data Sets (fev/2026, 329 MB): contêm <code>CommonEquityTierOneCapitalRatio</code> e o requisito mínimo de CET1 para JPM e AXP, "
             "mas com vários valores por data (holding × banco subsidiário, abordagem padronizada × avançada) distinguidos por dimensões em <code>dim.tsv</code>. "
             "Fonte viável para a v1.1, exigindo a resolução dessas dimensões. JPM e AXP ficam N/A nesta prova de conceito.</li>"
             "<li>Brasil: CET1 e requisito próprio (4,5% + Adicional de Capital Principal / RWA) via BCB IF.data, trimestre mais recente; NU usa o conglomerado prudencial brasileiro (Nu Financeira).</li></ul>")
    # ------------------------------------------------ corrections & deviations
    h.append("<h2>11. Correções de pipeline após o congelamento e desvios do plano</h2>"
             "<p class='small muted'>Nenhum peso, âncora, limiar ou corte foi alterado. As correções abaixo são de mapeamento e de qualidade de dados, aplicadas de forma uniforme e antes da execução do backtest.</p><ol class='small'>"
             "<li>IPC: a BLS não publicou o CPI de out/2025; a média usa os meses disponíveis quando há ≥ 10 de 12 (sinalizado).</li>"
             "<li>Ano fiscal válido exige arquivamento próprio em até 12 meses após o encerramento (anos conhecidos só por comparativos de filings posteriores não têm demonstrações completas). Regra de metadado, não de valor.</li>"
             "<li>Balanço de abertura: ausente quando não há ativo total do ano anterior (primeiro ano do registrante): média só com o fechamento.</li>"
             "<li>Regra de evidência (G3): ausência é lacuna quando o componente existe nos dois anos vizinhos (antes: em qualquer ano), ou, para dívida, quando há juros relevantes no ano.</li>"
             "<li>Dívida na SEC ausente: resolvida por intervalo (pior caso = passivo total) em vez de N/A; arrendamentos/provisões ausentes: pior caso = passivos não classificados.</li>"
             "<li>Somatórios de FCF e accruals viram lacuna quando capex/SBC são desconhecidos (o pior caso do somatório é ilimitado).</li>"
             "<li>Mapeamento: CPV/LAIR/EBIT/juros/dívida com tags adicionais (domestic + foreign, juros líquidos, SeniorNotes, DebtInstrumentCarryingAmount, conversíveis); aplicações de curto prazo por primeira tag disponível (sem somar conceitos sobrepostos); caixa + aplicações > ativo total → lacuna.</li>"
             "<li>CVM: escolha do escopo pelo ativo total > 0; terceiro modelo de balanço (seguradoras, sem conta de empréstimos → dívida zero estrutural); lucro líquido pela última linha de resultado do período; bancos com pessoal/administrativas/tarifas em 3.04 (estrutura COSIF).</li>"
             "<li>Identidade: CNPJ de BPAC11 e EQPA3 pelo cadastro da CVM; KLBN4 pelo grupo de classes; CIKs antecessores de BLK e XOM (re-registro em holding nova); NU com capital do IF.data.</li>"
             "<li>Inadimplência E–H: o relatório por nível de risco saiu do IF.data após a Res. CMN 4.966; usa o último trimestre disponível (sinalizado).</li>"
             "<li>Desvios do plano: TTM (§5.3) não implementado na prova de conceito (T = último ano fiscal na foto e no backtest); variante de seguradora BR sem subscrição declarada antes do cálculo (a CVM não estrutura prêmios/sinistros); lista <code>no_cogs</code> derivada mecanicamente do formato das demonstrações e congelada antes das notas.</li></ol>")
    # ------------------------------------------------ limitations
    h.append("<h2>12. Limitações identificadas</h2><ul class='small'>"
             "<li><b>Monotonicidade bruta na SEC:</b> G1 e as travas não tiveram violação. Em G2/G3 houve violações pequenas quando a tag removida tem uma alternativa reportada (ex.: sem <code>OperatingIncomeLoss</code>, o EBIT é derivado; sem o caixa, entra a tag que inclui caixa restrito). A garantia vale no nível dos campos canônicos; para tags brutas da SEC ela depende de congelar a escolha de tag por empresa (proposta para a v1.1).</li>"
             "<li><b>Dados de entrada de trava ausentes disparam a trava:</b> AAPL deixou de marcar despesa de juros após o ano fiscal de 2023; a cobertura fica indefinida e a trava T1 limita a nota a 2★. É consequência direta da regra de pior caso aprovada.</li>"
             "<li><b>Classificação contábil do investimento:</b> locadoras (frota) e incorporadoras lançam o investimento principal no caixa operacional; o CFO negativo aciona T4 (1★). Mesmo problema que motivou a métrica neutra das concessões; candidato a ajuste setorial na v1.1.</li>"
             "<li><b>Cobertura de juros no Brasil:</b> sem juros pagos identificáveis, usa as despesas financeiras totais (inclui variação cambial e outros encargos); juros de arrendamento IFRS 16 entram como dívida.</li>"
             "<li><b>Financeiras cativas e corretoras:</b> a dívida consolidada da Toyota inclui o braço financeiro; IBKR fica N/A (sem EBIT).</li>"
             "<li><b>Tags próprias:</b> Toyota, CDNS, INTU, TMO e ORCL só reportam o custo da receita em tags próprias; ficaram como <code>no_cogs</code>.</li>"
             "<li><b>Point-in-time na CVM:</b> só a versão final de cada DFP existe nos arquivos; anos com reapresentação posterior à data de avaliação viram lacuna PIT. A recuperação de originais pelo RAD foi só parcial.</li>"
             "<li><b>Inflação:</b> o teste pelo estoque perpétuo dá φ ≈ 1 (favorece a PPC), mas com erro-padrão alto; o resíduo entre países não está estatisticamente determinado.</li>"
             "<li><b>Âncoras com contaminação temporal leve:</b> a taxa-base de Mauboussin (1990–2022) inclui anos do período de teste.</li>"
             "<li><b>Eventos amplos:</b> a definição pré-registrada (inclui alavancagem > 4,5x e emissão > 20% do PL) gera taxas altas; a meta de < 5% em 5★ não foi atingida.</li>"
             "<li><b>Universo do dashboard enviesado para qualidade:</b> muitos 4–5★ não indicam erro de calibração.</li></ul>")
    return "".join(h) + "</main></body></html>"


def write() -> str:
    html_text = build_report()
    path = OUT_DIR / "report.html"
    path.write_text(html_text, encoding="utf-8")
    return str(path)
