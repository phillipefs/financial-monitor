"""v1.1.1 audit and corrective-release report (Portuguese, for the user's review): v1.0 x v1.1 x v1.1.1."""
from __future__ import annotations

import html
import json
import math
from collections import Counter

from .baseline import BASELINE_DIR, EXTERNAL_ROOT, freeze_manifest_path
from .config import OUT_DIR
from .report import CSS, _fmt, _stars

ORDER = ("L1", "L2", "L3", "L4", "L5")


def _j(path):
    try:
        return json.loads(open(path, encoding="utf-8").read())
    except Exception:
        return {}


def _e(x) -> str:
    return html.escape(str(x)) if x is not None else "—"


def _p(x, d=1):
    return _fmt(x, pct=True, d=d)


def _tab(headers, rows, raw=()) -> str:
    """rows: list of lists; columns whose index is in ``raw`` are inserted as HTML."""
    if not rows:
        return '<p class="muted">Sem dados.</p>'
    out = ["<table><tr>" + "".join(f"<th>{_e(h)}</th>" for h in headers) + "</tr>"]
    for r in rows:
        cells = []
        for i, v in enumerate(r):
            num = isinstance(v, (int, float)) and not isinstance(v, bool)
            txt = v if i in raw else (_fmt(v) if num else _e(v))
            cells.append(f'<td{" class=num" if num else ""}>{txt}</td>')
        out.append("<tr>" + "".join(cells) + "</tr>")
    return "".join(out) + "</table>"


def _ok(b) -> str:
    return '<span class="ok">passa</span>' if b else '<span class="bad">não passa</span>'


def _disp(v: dict) -> str:
    r = v.get("rating")
    if not isinstance(r, int):
        return f'<span class="na">{_e(r)}</span>'
    d = v.get("display") or f"{r}★"
    return f'{_stars(r)} <span class="small muted">{_e(d)}</span>'


def _star_rows(rows):
    return {int(x["rating"]): x for x in rows or []}


def _rates_line(rows) -> str:
    t = _star_rows(rows)
    return " · ".join(f"{k}★ {_p(t[k]['rate'])}" for k in sorted(t))


def write() -> str:
    v10 = (_j(BASELINE_DIR / "v1.0" / ".cache" / "fundamentals" / "out" / "snapshot.json") or {}).get("companies", {})
    s11 = (_j(OUT_DIR / "snapshot_v11.json") or {}).get("companies", {})
    S111 = _j(OUT_DIR / "snapshot_v111.json")
    s111 = S111.get("companies", {})
    cal, rep = _j(OUT_DIR / "results_v111_cal.json"), _j(OUT_DIR / "results_v111_rep.json")
    rep11, cal11 = _j(OUT_DIR / "results_v11_rep.json"), _j(OUT_DIR / "results_v11_cal.json")
    banks, pros = _j(OUT_DIR / "results_v111_banks.json"), _j(OUT_DIR / "results_v111_prospective.json")
    pros11 = _j(OUT_DIR / "results_v11_prospective.json")
    paired = _j(OUT_DIR / "results_v111_paired.json")
    sc11, sc111 = _j(OUT_DIR / "selfcheck_v11.json"), _j(OUT_DIR / "selfcheck_v111.json")
    det, audit = _j(OUT_DIR / "determinism_v111.json"), _j(OUT_DIR / "audit_v111.json")
    fz11, fz111 = _j(freeze_manifest_path("v1.1")), _j(freeze_manifest_path("v1.1.1"))
    H = [f"<!DOCTYPE html><html lang='pt-BR'><head><meta charset='utf-8'><title>Fundamentals v1.1.1 — auditoria e versão corretiva</title>"
         f"<style>{CSS} .box{{background:#141c25;border:1px solid #243140;border-radius:8px;padding:12px 16px;margin:10px 0}}</style></head><body><main>"]
    H.append("<h1>Fundamentals v1.1.1 — auditoria técnica e versão corretiva</h1>")
    pv = S111.get("provenance", {})
    H.append(f"<p class='muted small'>Gerado a partir do commit {_e((pv.get('git_head') or '')[:12])} "
             f"(fundamentals/ {'limpo' if pv.get('package_clean') else 'com alterações'}) · spec {_e((pv.get('spec_sha256') or '')[:16])} · "
             f"código {_e((pv.get('code_sha256') or '')[:16])} · congelamento v1.1.1 {_e(fz111.get('frozen_at'))}. "
             "Nada foi integrado ao dashboard, publicado ou enviado (push).</p>")

    # ------------------------------------------------------------ 1. summary
    ce = rep.get("criteria_eval", {})
    main = [k for k in ("C1_adverse_monotone", "C2_eventv10_monotone", "C3_5star_adverse", "C4_spearman", "C5_stability",
                        "C6_parity_country", "C7_parity_models") if k in ce]
    passed = [k.split("_")[0] for k in main if ce[k].get("pass")]
    failed = [k.split("_")[0] for k in main if not ce[k].get("pass")]
    lad = {r["spec"]: r for r in rep.get("ladder", [])}
    H.append("<h2>1. Resumo</h2><div class='box'><ul>")
    H.append(f"<li><b>Critérios pré-registrados na replicação (D 2019–2022, não é avaliação fora da amostra):</b> passam {', '.join(passed) or 'nenhum'}; "
             f"não passam {', '.join(failed) or 'nenhum'}. O C3 agora é avaliado como o plano previa (limite superior do IC de Wilson abaixo da meta).</li>")
    if rep:
        H.append(f"<li><b>Evento adverso relevante por estrela (v1.1.1):</b> {_rates_line(rep['tables']['L5']['adverse'])}. "
                 f"<b>E_v1.0:</b> {_rates_line(rep['tables']['L5']['event'])}. Spearman com o ROIC futuro: {_fmt(rep['spearman']['L5'].get('rho'), d=3)}.</li>")
    ch11 = sum(1 for t, r in s111.items() if str(s11.get(t, {}).get("versions", {}).get("L5", {}).get("rating")) != str(r.get("versions", {}).get("L5", {}).get("rating")))
    H.append(f"<li><b>Dashboard:</b> {ch11} ativos mudam de estrela entre v1.1 e v1.1.1 (lista completa na seção 3).</li>")
    H.append("</ul></div>")

    # ------------------------------------------------------------ 2. findings
    H.append("<h2>2. Achados da auditoria e correções</h2>")
    a1 = audit.get("item1_regulatory", {})
    bt = a1.get("backtest_br_banks", {})
    stale = audit.get("item2_staleness", [])
    cov = audit.get("item2_sec_coverage", {})
    conf = audit.get("item4_confidence", {})
    hh = audit.get("item6_hashes", {})
    items = [
        ("1. Código C0080329 em BBAS3 e NU",
         "C0080329 é o conglomerado prudencial do Banco do Brasil. Para holdings estrangeiras (NU), a v1.1 consultava o IF.data com o CNPJ fictício "
         "00000000000000; a raiz 00000000 é a raiz real do CNPJ do BB, e a busca por líder casava primeiro. Com isso a NU recebia o capital do BB como contexto "
         "e a <b>inadimplência E–H do BB entrava na nota da NU</b>. A busca por nome tinha ainda um recurso à primeira palavra do nome, que podia casar com qualquer instituição.",
         f"Holding sem CNPJ brasileiro: só busca por nome inequívoco, sempre 'parcial'. A regra de entidade passa a valer para <b>todo</b> indicador regulatório "
         f"(capital e inadimplência), não só para o capital; o recurso à primeira palavra foi removido. NU passa ao próprio conglomerado (C0084693, só contexto). "
         f"Códigos duplicados no dashboard: v1.1 {_e(a1.get('v11_duplicate_prudential_codes'))} → v1.1.1 {_e(a1.get('v111_duplicate_prudential_codes') or 'nenhum')}. "
         f"Bancos BR do backtest: {bt.get('evaluations')} avaliações de {bt.get('companies')} empresas reconferidas; casamentos por tipo {_e(bt.get('by_kind'))}."),
        ("2. TSM e NU com demonstrações de 2024",
         "O arquivo companyfacts da SEC (baixado em 26/12/2026) não traz os fatos IFRS dos 20-F do exercício de 2025 entregues em 2026 (TSM: só fatos dei/srt; NU: nada). "
         "O problema é sistemático: atinge 230 emissores de 20-F em 2026, além de 13 de 40-F, 9 de 10-K e 80 de 10-Q, e ~390 formulários anteriores de emissores principais. "
         "No dashboard: NU, TSM, TM (20-F do exercício mais recente), SPGI (10-K 2024) e NEE (um 10-Q).",
         f"Complemento pelos Financial Statement Data Sets da SEC (num.txt, emissor principal, valores sem dimensão, datas ajustadas às datas exatas da empresa). "
         f"{cov.get('missing_primary_filings')} formulários ausentes identificados, {cov.get('recovered_with_values')} recuperados com valores. "
         f"Defasagem no dashboard: v1.1 {sum(1 for x in stale if x.get('v11_stale'))} ativos com exercício mais antigo que o último formulário anual; "
         f"v1.1.1 {sum(1 for x in stale if x.get('v111_stale'))}."),
        ("3. Defasagem da inadimplência bancária",
         "A inadimplência E–H vem do relatório 8 do IF.data (níveis de risco da Res. 2.682), que acabou em dez/2024 com a Res. CMN 4.966. A v1.1 usava esse último "
         "trimestre (dez/2024) em todos os bancos, ao lado de capital de set/2026. O relatório 16 (Res. 4.966) traz 'ativos problemáticos' e 'inadimplência', mas é outro "
         "conceito e não há trimestre de sobreposição para provar equivalência.",
         "E–H com mais de 15 meses (limiar de 'defasado' do plano v1.0, §13) não entra na nota: vira lacuna (tipo dados) e aparece como contexto, com os indicadores da "
         "Res. 4.966 ao lado, só informativos. Nos backtests (D 2012–2022) a inadimplência do trimestre de junho do ano de D continua valendo (6 meses). "
         "Um indicador sucessor com âncoras próprias exige nova versão (v1.2), com validação prospectiva."),
        ("4. Confiança High em notas indeterminadas ou com dado crítico ausente",
         f"A regra herdada da v1.0 só olhava anos e cobertura, e a cobertura conta limites e travas presumidas como observados. Na v1.1: "
         f"{len(conf.get('v11_high_contradictions', []))} notas com confiança High sendo indeterminadas, limitadas por dados ou com trava presumida.",
         f"Indeterminada → Low; limitada por dados → no máximo Medium; dado crítico ausente (trava presumida por dado ausente, indicador central só limitado, lacuna em D1/D3, "
         f"TTM incompleto, indicador regulatório não pontuado) → no máximo Medium. Contradições na v1.1.1: {len(conf.get('v111_high_contradictions', []))}."),
        ("5. Cinco violações G3",
         "Causa comum: o ajuste H2 somava o custo do arrendamento operacional ao EBITDA mesmo quando o passivo estava ausente e era tratado como zero (inclusive sem remoção, "
         "p.ex. PG 2019–2021), e o passivo de abertura também virava zero. Além disso, dois indicadores relativos não respeitavam o pior caso do intervalo de capital investido: "
         "emissão líquida/CI (denominador maior melhora a nota) e queda relativa do ROIC (não monotônica).",
         "Evidência no mesmo ano (custo de arrendamento ASC 842 reportado ou parcelas do passivo) → lacuna, nunca zero, também na abertura; limites comprováveis do passivo "
         "(parcelas reportadas = piso; total não descontado da tabela de vencimentos = teto); emissão líquida pelo pior dos dois sentidos; queda relativa do ROIC vira lacuna "
         "em qualquer ano com CI em intervalo."),
        ("6. Consistência dos hashes",
         f"O manifesto da v1.1 registrou hashes dos bytes do disco (CRLF no Windows): spec {_e(str(hh.get('v11', {}).get('manifest_spec_sha256'))[:16])} × blob da tag "
         f"{_e(str(hh.get('v11', {}).get('spec_tag_blob_sha256'))[:16])}; código {_e(str(hh.get('v11', {}).get('manifest_code_sha256'))[:16])} × tag "
         f"{_e(str(hh.get('v11', {}).get('code_from_tag_blobs_sha256'))[:16])}: <b>não reproduzíveis</b> a partir da tag. O snapshot foi gerado 18 min antes do congelamento "
         f"(hash de spec registrado {_e(hh.get('snapshot_v11_spec_hash_recorded'))}, anterior à gravação dos critérios no spec) e não registrava hash de código; "
         "notes11.py mudou depois do congelamento. Reprodução do snapshot v1.1 com o código congelado: idêntico, exceto FTNT, o que revelou "
         "<b>não determinismo entre processos</b> (ver achado adicional A).",
         f"Hash canônico = sha256 do texto com fim de linha LF (= conteúdo do git); spec finalizado antes de qualquer hash; toda saída grava proveniência (spec, código, commit, "
         f"árvore limpa); verificação pela tag: {_e(hh.get('v111'))}. Determinismo entre processos (3 sementes): {_e(det.get('ok'))} "
         f"({det.get('companies')} ativos, diferenças: {_e(det.get('differing'))})."),
        ("7. Critério de 5★: planejado × usado",
         "Plano v1.0: eventos (E_v1.0) em 5★ < 5%. Plano v1.1 (§11): taxa de evento adverso relevante em 5★ com <b>limite superior do IC</b> abaixo da meta derivada da calibração. "
         "Congelado/avaliado na v1.1: <b>estimativa pontual</b> ≤ 0,136 (meta = limite superior de Wilson da calibração + 0,5 pp). O 'passa' do C3 na v1.1 dependia desse desvio.",
         "v1.1.1 avalia o C3 como planejado (limite superior de Wilson < 0,136; meta não alterada) e mostra lado a lado a forma congelada da v1.1 e o critério original da v1.0 (seção 6)."),
        ("8. Comparação pareada v1.0 × v1.1",
         "As tabelas da v1.1 comparavam conjuntos diferentes de empresas e anos (a cobertura mudou entre versões).",
         "Nova análise sobre os mesmos pares (empresa, D) avaliados nas duas versões e com o mesmo desfecho, separando entradas e saídas de cobertura (seção 7)."),
        ("A. (adicional) Não determinismo da emenda de tags",
         "Os grupos de equivalentes de classe A eram conjuntos (set); a ordem de iteração depende da semente de hash de cada processo. Com mais de um equivalente no mesmo ano, "
         "a escolha variava entre execuções e entre os workers do backtest (FTNT 2009–2016: receita total ou só de produtos). "
         f"Empresas do universo de validação expostas (receita total e de produtos com valores diferentes no mesmo ano, sem a tag nova): "
         f"{_e((hh.get('seed_dependent_revenue_splice_exposure') or {}).get('companies'))}.",
         "Equivalentes em ordem declarada (conceitos totais primeiro); conceitos só de produtos (SalesRevenueGoodsNet, CostOfGoodsSold) só valem como equivalentes do total "
         "quando o ano não reporta a contrapartida de serviços; teste de determinismo entre processos no selfcheck."),
        ("C. (adicional) Componentes somados sem regra de evidência",
         "Capex, SBC, emissões, recompras e dividendos montados pela soma de componentes (sem tag agregada) somavam os componentes presentes no ano: remover um "
         "componente encolhia o total em vez de gerar lacuna. Ex.: VST, capex = imobilizado + intangíveis; sem a tag de imobilizado em qualquer ano, o FCF subia e a nota "
         "passava de 2★ para 3★. O sorteio de 2 tags por empresa do selfcheck da v1.1 não pegou o caso.",
         "Regra de evidência por componente (como já valia para a dívida): componente presente nos anos vizinhos, ou no último AF para o TTM, e ausente no ano → o campo vira "
         "lacuna; capex e SBC também no último ano. Varredura G3 exaustiva (todas as tags opcionais × últimos 8 exercícios × todas as empresas SEC do dashboard) passou a "
         "fazer parte dos testes."),
        ("D. (adicional) Direção do pior caso em indicadores com o intervalo no denominador ou em comparação entre anos",
         "Com o passivo de arrendamento em lacuna, o NOPAT ia ao seu limite inferior, que é o pior caso do ROIC mas o melhor caso de FCF/NOPAT (utilities; VST). "
         "Na trava de deterioração (T8), baixar o ROIC de anos anteriores reduzia a mediana de referência e podia desligar a trava. "
         "E o 'melhor caso' do NOPAT usava o limite inferior também em S_sup.",
         "Intervalos por ano de NOPAT, ROIC e dívida líquida; FCF/NOPAT avaliado nos dois extremos (pior em S_inf, melhor em S_sup); T8 avaliada no próprio pior caso "
         "(anos recentes no limite inferior, anteriores no superior; alavancagem atual alta, anterior baixa) e melhor caso; S_sup com o maior componente de juros no NOPAT."),
        ("E. (adicional) Interações da regra de evidência",
         "(i) Dois anos ausentes vizinhos se anulavam: cada um deixava de estar 'entre presenças' e ambos viravam zero (KLAC: sem o imobilizado de 2025, capex 2025 e 2026 "
         "zerados, nota de 2★ para 5★). (ii) Lacuna no último AF virava 'não tinha' no TTM (capex TTM zero). (iii) A evidência no mesmo ano era marcada depois de "
         "calculada a presença dos vizinhos (MU: passivo de arrendamento do último ano zerado). (iv) A regra de fim de série olhava só um ano para trás: SBC, capex ou "
         "D&A que deixam de aparecer por dois anos ou mais viravam zero (UNP: SBC 2024–2025).",
         "Lacuna estabelecida permanece lacuna e conta como evidência para os vizinhos; lacuna no AF gera lacuna no TTM; evidência no mesmo ano avaliada antes; para "
         "componentes recorrentes, toda a sequência final ausente após a última presença é lacuna (regra do plano A§5.6)."),
        ("F. (adicional) Contagem dupla no limite da dívida",
         "Com o total da dívida em lacuna, o teto da dívida era o passivo total, e arrendamentos e provisões conhecidos eram somados por cima: o pior caso conjunto "
         "excedia o passivo total, e remover o arrendamento melhorava a nota (SPGI).",
         "Teto da dívida = passivo total − arrendamentos − provisões conhecidos (limite comprovável)."),
        ("G. (adicional) Exclusão de ganho atípico do TTM com intervalos",
         "A regra da v1.0 que exclui T quando ele supera mediana + 4·MAD depende da própria série; com anos em intervalo, baixar um ano mudava a exclusão e podia "
         "subir o blend do ROIC (DDOG).",
         "Com intervalos, o blend é limitado sobre os dois estados da exclusão (mínimo em S_inf, máximo em S_sup); sem intervalos, a regra da v1.0 fica igual."),
        ("H. (adicional) Limite conjunto de arrendamento e provisões",
         "Com arrendamento e provisões ambos em lacuna, as provisões iam a zero porque o limite do arrendamento consumia todo o passivo residual. Com o teto comprovável "
         "do arrendamento (correção 5), essa premissa deixou de valer e remover o passivo de arrendamento passava a melhorar a nota (TSLA, HEI, WM).",
         "As provisões sempre recebem o passivo residual que sobra depois do arrendamento efetivamente usado."),
        ("I. (adicional) 'Alternativa comprovada' por coincidência",
         "Uma tag alternativa emendava anos sem a tag congelada se as duas coincidissem (≤ 0,5%) em um único período comum. Na CME, sem a tag de caixa num ano, entrava "
         "o caixa incluindo o caixa restrito da câmara de compensação (US$ 93,1 bi contra US$ 2,9 bi), o que melhorava o ROIC.",
         "A alternativa só emenda um ano se coincidir com a tag congelada no(s) período(s) comum(ns) mais próximo(s) desse ano (no mesmo formulário quando possível). "
         "Exigir coincidência em todos os períodos foi testado e rejeitado: recusava emendas legítimas (INTC: PL total = PL da controladora antes de existirem minoritários). "
         "Emendas dentro da tolerância de 0,5% podem mover a nota marginalmente nos dois sentidos (caso-limite documentado no G2-tag)."),
        ("B. (adicional) Spearman da regra de adoção e da escada",
         "Na calibração, o Spearman usado na regra de adoção (L4×L3, L5×L4) e na escada usava D 2012–2015; para D 2014–2015 a janela de ROIC futuro cruza o corte C (2018), "
         "contra a separação temporal do plano (A§11.3).",
         "v1.1.1 usa a janela de ROIC da calibração (D 2012–2013) em todas as métricas de Spearman."),
    ]
    for title, found, fix in items:
        H.append(f"<h3>{title}</h3><p><b>Achado.</b> {found}</p><p><b>Correção.</b> {fix}</p>")

    # ------------------------------------------------------------ 3. dashboard ratings
    H.append("<h2>3. Classificações de todos os ativos do dashboard (v1.0 · v1.1 · v1.1.1)</h2>")
    rows, cnt = [], Counter()
    for t in sorted(s111):
        r = s111[t]
        if r.get("base_model") == "not_company":
            continue
        a0 = v10.get(t, {})
        a1 = s11.get(t, {}).get("versions", {}).get("L5", {})
        a2 = r.get("versions", {}).get("L5", {})
        changed = str(a1.get("rating")) != str(a2.get("rating"))
        cnt["changed" if changed else "same"] += 1
        why = ""
        if changed or a1.get("display") != a2.get("display") or a1.get("confidence") != a2.get("confidence"):
            lim = [l.get("reason") for l in (a2.get("limiters") or []) if l.get("kind") == "data"][:2]
            why = "; ".join([x for x in lim if x] + [x for x in (a2.get("confidence_reasons") or []) if "critical" in x or "indeterminate" in x or "data-limited" in x][:1])
        rows.append([t, a2.get("model") or r.get("base_model"), _stars(a0.get("rating")) if a0 else "—", _disp(a1), _disp(a2),
                     f"{_e(a1.get('confidence'))} → {_e(a2.get('confidence'))}", a2.get("last_fy") or "—", _e(why[:220]) if why else ("" if not changed else "ver seção 2")])
    H.append(f"<p class='muted'>{cnt['changed']} mudanças de estrela v1.1 → v1.1.1; {cnt['same']} sem mudança de estrela.</p>")
    H.append(_tab(["ativo", "modelo", "v1.0", "v1.1", "v1.1.1", "confiança v1.1 → v1.1.1", "último AF (v1.1.1)", "motivo (dados/confiança)"], rows, raw=(2, 3, 4, 5)))
    dist = {v: Counter(str(s.get(t, {}).get("versions", {}).get("L5", {}).get("rating") if v != "v1.0" else v10.get(t, {}).get("rating"))
                       for t in s111 if s111[t].get("base_model") != "not_company") for v, s in (("v1.0", v10), ("v1.1", s11), ("v1.1.1", s111))}
    H.append(_tab(["versão"] + [f"{k}★" for k in (5, 4, 3, 2, 1)] + ["N/A"],
                  [[v] + [dist[v].get(str(k), 0) for k in (5, 4, 3, 2, 1)] + [dist[v].get("N/A", 0)] for v in ("v1.0", "v1.1", "v1.1.1")]))
    dets = Counter()
    for t, r in s111.items():
        x = r.get("versions", {}).get("L5", {})
        if isinstance(x.get("rating"), int):
            g = (x.get("rating_max") or x["rating"]) - x["rating"]
            dets[("indeterminada" if g >= 2 else "limitada" if g == 1 else "determinada", x.get("confidence"))] += 1
    H.append(_tab(["situação", "confiança", "ativos"], [[a, b, n] for (a, b), n in sorted(dets.items())]))

    # ------------------------------------------------------------ 4. banks
    H.append("<h2>4. Bancos: entidade, capital e inadimplência</h2>")
    brow = []
    for x in a1.get("dashboard", []):
        c11, c111 = x.get("v11_codes") or {}, x.get("v111_codes") or {}
        nc = x.get("v111_npl_context") or {}
        q = x.get("v111_res4966_context") or {}
        brow.append([x["ticker"], f"{c11.get('prudential')} ({c11.get('match')})" if c11 else "—", f"{c111.get('prudential')} ({c111.get('match')})" if c111 else "—",
                     f"{(x.get('v11_npl') or {}).get('anomes')} {_p((x.get('v11_npl') or {}).get('npl_eh'))}",
                     (f"{nc.get('anomes')} {_p(nc.get('npl_eh'))} — não pontuada" if nc.get("anomes") else ("pontuada" if (x.get("v111_npl") or {}).get("anomes") else "—")),
                     f"{_p(q.get('problem_assets_share'))} / {_p(q.get('delinquency_share'))}" if q else "—",
                     x.get("v111_capital") or (f"contexto: {x.get('v111_capital_context')}" if x.get("v111_capital_context") else "—"),
                     _stars(x.get("v11_rating")), _e(x.get("v111_display") or x.get("v111_rating"))])
    H.append(_tab(["banco", "conglomerado v1.1", "conglomerado v1.1.1", "E–H usada na v1.1", "E–H na v1.1.1", "Res. 4.966 (ativos probl. / inadimpl.) — contexto",
                   "capital na nota", "v1.1", "v1.1.1"], brow, raw=(7,)))
    sens = audit.get("item3_npl_sensitivity") or []
    if sens:
        H.append("<h3>Sensibilidade (só informativa, não adotada): nota dos bancos BR conforme a inadimplência usada</h3>")
        H.append("<p class='muted small'>Mesmas âncoras da E–H. 'E–H dez/2024 pontuada' reproduz a escolha da v1.1; 'ativos problemáticos pontuados' simula um sucessor "
                 "sem âncoras próprias. A v1.1.1 não pontua nenhum dos dois.</p>")
        H.append(_tab(["banco", "E–H dez/2024", "ativos problemáticos (Res. 4.966)", "inadimplência (Res. 4.966)", "v1.1.1", "se E–H dez/2024 pontuada",
                       "se ativos problemáticos pontuados"],
                      [[x["ticker"], _p(x.get("eh_2024_12")), _p(x.get("problem_assets_share")), _p(x.get("delinquency_share")),
                        _e(x.get("v111_display") or x.get("v111")), _e(x.get("if_stale_eh_scored")), _e(x.get("if_problem_assets_scored"))] for x in sens]))
    cases = bt.get("cases") or []
    if cases:
        H.append("<h3>Backtest BR: avaliações cujo conglomerado mudou ou vinha de casamento por nome</h3>")
        H.append(_tab(["CNPJ", "nome", "D", "v1.1", "v1.1.1"], [[c["cnpj"], c["name"][:40], c["D"], f"{c['v11'].get('prudential')} ({c['v11'].get('match')})",
                                                                 f"{c['v111'].get('prudential')} ({c['v111'].get('match')})"] for c in cases[:40]]))

    # ------------------------------------------------------------ 5. property tests
    H.append("<h2>5. Testes de propriedade (v1.1 × v1.1.1)</h2>")
    trow = []
    for k in ("G1", "G2", "G2-tag", "G2-pres", "G3", "G4", "gates"):
        a, b = sc11.get(k, {}), sc111.get(k, {})
        trow.append([k, f"{a.get('tests')} / {len(a.get('violations') or [])} / {len(a.get('limit_cases') or [])}",
                     f"{b.get('tests')} / {len(b.get('violations') or [])} / {len(b.get('limit_cases') or [])}"])
    for k in ("G5_rating_le_max", "partial_capital_never_scored", "partial_or_stale_npl_never_scored", "regulatory_codes_unique", "confidence_consistent",
              "synthetic_cash", "seal_guard", "determinism", "no_price_modules", "anchors_monotone"):
        trow.append([k, _e((sc11.get(k) or {}).get("ok", "—")), _e((sc111.get(k) or {}).get("ok"))])
    trow.append(["determinismo entre processos (3 sementes)", "não testado", _e(det.get("ok"))])
    g3f = _j(OUT_DIR / "g3full_v111.json")
    if g3f:
        trow.append(["G3 exaustivo (todas as tags × 8 anos × empresas SEC)", "não testado",
                     f"{g3f.get('tests')} / {len(g3f.get('violations') or [])} / {len(g3f.get('limit_cases') or [])}"])
    trow.append(["golden (WEG, Taesa, Itaú)", _e((sc11.get("golden") or {}).get("all_ok")), _e((sc111.get("golden") or {}).get("all_ok"))])
    H.append(_tab(["teste", "v1.1 (testes / violações / casos-limite)", "v1.1.1"], trow))
    if sc111.get("G3", {}).get("violations"):
        H.append(f"<p class='bad'>Violações G3 remanescentes (selfcheck): {_e(sc111['G3']['violations'])}</p>")
    if g3f.get("violations"):
        H.append(f"<p class='bad'>Violações no G3 exaustivo: {_e(g3f['violations'][:30])}</p>")
    if g3f.get("limit_cases"):
        H.append(f"<p class='muted small'>Casos-limite do G3 exaustivo (remoção no primeiro/último ano do registro ou da tag: indistinguível de o componente começar/acabar ali): "
                 f"{len(g3f['limit_cases'])}; exemplos {_e(g3f['limit_cases'][:8])}.</p>")

    # ------------------------------------------------------------ 6. criteria
    H.append("<h2>6. Critérios pré-registrados (replicação D 2019–2022, rotulada como não fora da amostra)</h2>")
    t11 = _star_rows(rep11.get("tables", {}).get("L5", {}).get("adverse"))
    r5 = t11.get(5, {})
    ce11 = rep11.get("criteria_eval", {})
    crow = []
    names = {"C1_adverse_monotone": "C1 adverso monotônico", "C2_eventv10_monotone": "C2 E_v1.0 monotônico", "C3_5star_adverse": "C3 5★ (adverso)",
             "C4_spearman": "C4 Spearman ≥ 0,609", "C5_stability": "C5 estabilidade ≥ 75%", "C6_parity_country": "C6 paridade BR×EUA (TOST)",
             "C7_parity_models": "C7 paridade entre modelos"}
    for k, nm in names.items():
        a, b = ce11.get(k, {}), ce.get(k, {})
        if k == "C3_5star_adverse":
            v11_planned = r5.get("wilson_hi") is not None and r5["wilson_hi"] < 0.136
            crow.append([nm, f"{_ok(a.get('pass'))} (pontual {_p(r5.get('rate'))})", f"{_ok(v11_planned)} (limite sup. {_p(r5.get('wilson_hi'))}, n={r5.get('n')})",
                         f"{_ok(b.get('pass'))} (limite sup. {_p(b.get('value'))}, pontual {_p(b.get('point'))}, n={b.get('n')})"])
        else:
            vv = lambda x: _fmt(x.get("value"), d=3) if isinstance(x.get("value"), float) else ""
            crow.append([nm, f"{_ok(a.get('pass'))} {vv(a)}", f"{_ok(a.get('pass'))} {vv(a)}", f"{_ok(b.get('pass'))} {vv(b)}"])
    H.append(_tab(["critério", "v1.1 como congelada", "v1.1 como planejado", "v1.1.1 (como planejado)"], crow, raw=(1, 2, 3)))
    c3o = ce.get("C3_v10_original", {})
    H.append(f"<p>Critério original da v1.0 (E_v1.0 em 5★ &lt; 5%): v1.1.1 {_p(c3o.get('value'))} (n={c3o.get('n')}) → {_ok(c3o.get('pass'))}. "
             f"As metas C3 (0,136) e C4 (0,609) foram mantidas do congelamento da v1.1, sem recálculo.</p>")
    lg = rep.get("logit", {}).get("adverse_controls", {})
    if lg.get("tost_US"):
        tu = lg["tost_US"]
        H.append(f"<p>Paridade BR×EUA (logística com cluster e controles, desfecho adverso): OR {_fmt(tu.get('or'), d=2)} "
                 f"[IC90 {_fmt((tu.get('ci90') or [None, None])[0], d=2)}–{_fmt((tu.get('ci90') or [None, None])[1], d=2)}] → {_ok(tu.get('equivalent'))}.</p>")

    # ------------------------------------------------------------ 7. paired
    H.append("<h2>7. Comparação pareada (mesmas empresas e anos, mesmo desfecho)</h2>")
    H.append("<p class='muted'>Leitura: 'completo' = todas as avaliações com nota da versão; 'pareado' = só os pares (empresa, D) com nota nas duas versões. "
             "A diferença completo→pareado é o efeito da cobertura; pareado A→pareado B é o efeito da metodologia na mesma amostra. Desfecho tirado da versão mais nova.</p>")
    for key in ("rep:v1.0->v1.1", "rep:v1.0->v1.1.1", "rep:v1.1->v1.1.1", "cal:v1.0->v1.1", "cal:v1.0->v1.1.1", "cal:v1.1->v1.1.1"):
        pr = paired.get(key) or {}
        if not pr.get("available"):
            continue
        a, b = pr["a"], pr["b"]
        H.append(f"<h3>{'Replicação 2019–2022' if key.startswith('rep') else 'Calibração 2012–2015'}: {a} → {b}</h3>")
        H.append(f"<p class='small'>Pares com nota nas duas: {pr['pairs_rated_both']} ({pr['companies_both']} empresas) · só {a}: {pr['rated_a_only']} · só {b}: {pr['rated_b_only']} · "
                 f"mesma estrela: {_p(pr.get('same_star'))}" + (f" · concordância do desfecho E_v1.0 entre pipelines: {_p(pr.get('outcome_agreement_event'))}" if pr.get("outcome_agreement_event") is not None else "") + "</p>")
        for oc, lab in (("adverse", "evento adverso relevante"), ("event", "E_v1.0")):
            x = pr.get(oc)
            if not x:
                continue
            tabs = {k: _star_rows(x[k]) for k in ("a_full", "a_paired", "b_paired", "b_full")}
            rr = []
            for s in (1, 2, 3, 4, 5):
                rr.append([f"{s}★"] + [f"{_p(tabs[k].get(s, {}).get('rate'))} <span class='muted small'>(n={tabs[k].get(s, {}).get('n', 0)})</span>" for k in ("a_full", "a_paired", "b_paired", "b_full")])
            mono = x.get("monotone", {})
            rr.append(["monotônico"] + [_ok(mono.get(k)) for k in ("a_full", "a_paired", "b_paired", "b_full")])
            H.append(f"<p><b>{lab}</b> · taxa das saídas de cobertura (só {a}): {_p(x.get('exits_rate'))} · das entradas (só {b}): {_p(x.get('entries_rate'))}</p>")
            H.append(_tab(["estrela", f"{a} completo", f"{a} pareado", f"{b} pareado", f"{b} completo"], rr, raw=(1, 2, 3, 4)))
        sp = pr.get("spearman_paired")
        if sp:
            H.append(f"<p>Spearman pareado (mesmas avaliações, n={sp['n']}): {a} {_fmt(sp['a'], d=3)} · {b} {_fmt(sp['b'], d=3)}</p>")

    # ------------------------------------------------------------ 8. ladder
    H.append("<h2>8. Escada L1–L5 da v1.1.1</h2>")
    for nm, res in (("Calibração (D 2012–2015)", cal), ("Replicação (D 2019–2022)", rep)):
        lrows = []
        for r in res.get("ladder", []):
            lrows.append([r["spec"], r.get("rated"), _p(r.get("determined")), _p(r.get("indeterminate")),
                          " · ".join(_p(r.get(f"adverse_{k}")) for k in range(1, 6)), _e(r.get("adverse_monotone")), _fmt(r.get("spearman"), d=3)])
        H.append(f"<h3>{nm}</h3>" + _tab(["passo", "com nota", "determinadas", "indeterminadas", "adverso 1★…5★", "monotônico", "Spearman (janela ROIC)"], lrows))
    ad = cal.get("adoption", {})
    if ad:
        H.append(f"<p>Regra de adoção (calibração, Spearman na janela de ROIC): L4×L3 {_e(ad.get('L4_vs_L3', {}).get('adopted'))}; "
                 f"L5×L4 {_e(ad.get('L5_vs_L4', {}).get('adopted'))} (detecção de liquidez {_p(ad.get('L5_vs_L4', {}).get('sector', {}).get('liquidity_detection_old'))} → "
                 f"{_p(ad.get('L5_vs_L4', {}).get('sector', {}).get('liquidity_detection_new'))}).</p>")

    # ------------------------------------------------------------ 9. independent validation
    H.append("<h2>9. Validação independente e registros preservados</h2><ul>")
    H.append(f"<li><b>Foto prospectiva v1.1 (preservada):</b> {pros11.get('companies')} empresas em {pros11.get('D')}, sha256 {_e(pros11.get('sha256'))}; "
             f"conferida na v1.1.1: {_e((pros.get('v1_1_prospective_preserved') or {}).get('sha256') == pros11.get('sha256'))}.</li>")
    H.append(f"<li><b>Foto prospectiva v1.1.1 (nova, com o complemento SEC):</b> {pros.get('companies')} empresas em {pros.get('D')}, sha256 {_e(pros.get('sha256'))}; "
             f"distribuição {_e(pros.get('distribution'))}. Leituras em 12, 24 e 36 meses (primária).</li>")
    if banks:
        H.append(f"<li><b>Holdings bancárias dos EUA:</b> {banks.get('companies')} empresas; adverso L5 por estrela: {_rates_line(banks.get('tables', {}).get('L5', {}).get('adverse'))}; "
                 f"motivos de N/A: {_e(banks.get('na_reasons'))}.</li>")
    H.append("</ul>")

    # ------------------------------------------------------------ 10. limitations
    H.append("<h2>10. Limitações e pendências</h2><ul>")
    for x in [
        "A replicação 2019–2022 já foi vista (v1.0 e v1.1): não é avaliação fora da amostra. As correções da v1.1.1 vieram da auditoria de entradas e regras, não dos resultados; a validação plenamente independente segue sendo a prospectiva.",
        "Inadimplência bancária: com o fim da série E–H, os bancos brasileiros ficam sem esse indicador na nota até uma v1.2 definir o sucessor (ativos problemáticos da Res. 4.966) com âncoras e validação próprias; vários bancos passam a 'limitada por dados'.",
        "A queda relativa do ROIC vira lacuna sempre que algum ano tem capital investido em intervalo (regra conservadora). Um limite mais justo, válido para intervalos, é possível e fica como candidato a v1.2 (melhoraria notas; por isso não entrou numa versão corretiva).",
        "O complemento SEC pelos FS Data Sets usa datas arredondadas ao fim do mês, ajustadas às datas exatas conhecidas; formulários sem XBRL (antigos ou de co-registrantes) seguem ausentes.",
        "Os hashes da v1.1 não são reproduzíveis a partir da tag (registro feito sobre bytes CRLF); o conteúdo da v1.1 está preservado na tag, na branch órfã e na cópia externa, e o snapshot da v1.1 foi reproduzido com o código congelado (exceto a FTNT, por não determinismo).",
        "Os resultados arquivados da v1.1 (backtests com workers) podem ter variado na emenda de receita de empresas com dois equivalentes no mesmo ano; a v1.1.1 eliminou essa dependência.",
    ]:
        H.append(f"<li>{_e(x)}</li>")
    H.append("</ul>")
    H.append(f"<p class='muted small'>Cópias permanentes: tags fundamentals-v1.0-poc, fundamentals-v1.0-results, fundamentals-v1.1, fundamentals-v1.1-results, "
             f"fundamentals-v1.1.1, fundamentals-v1.1.1-results; branches órfãs baseline/fundamentals-v1.*; pasta externa {_e(EXTERNAL_ROOT)}.</p>")
    H.append("</main></body></html>")
    out = OUT_DIR / "report_v111.html"
    out.write_text("".join(H), encoding="utf-8")
    return str(out)
