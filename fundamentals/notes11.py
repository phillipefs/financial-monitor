"""Narrative notes of the v1.1 report (Portuguese), filled with computed numbers."""
from __future__ import annotations

import json
from collections import Counter

from .config import OUT_DIR


def _pct(x, d=1):
    return "—" if x is None else f"{100 * x:.{d}f}%"


def build(extra: dict) -> dict:
    snap = json.loads((OUT_DIR / "snapshot_v11.json").read_text(encoding="utf-8"))["companies"]
    disp = Counter(("indeterminada" if "Indeterminate" in str(r["versions"]["L5"].get("display")) else
                    "limitada" if "data-limited" in str(r["versions"]["L5"].get("display")) else
                    "determinada" if r["versions"]["L5"].get("display") else "sem nota") for r in snap.values())
    models = Counter(r["versions"]["L5"].get("model") for r in snap.values() if isinstance(r["versions"]["L5"].get("rating"), int))
    n = {"det": disp.get("determinada", 0), "lim": disp.get("limitada", 0), "ind": disp.get("indeterminada", 0)}
    changes = [
        {"title": "1. Ausência de informação × baixa confiança × risco comprovado",
         "html": f"<p>Cada trava, requisito e indicador é avaliado no pior e no melhor caso dos dados ausentes. A estrela conservadora segue a regra da v1.0; a estrela máxima vem do melhor caso. "
                 f"Limitadores tipados: <b>risco comprovado</b> (falha nos dois casos), <b>ausência de dado</b> (só no pior caso), histórico curto. Exibição: 'N★', 'N★ · limitada por dados' (diferença 1★) "
                 f"ou 'Indeterminada (N–M★)' (diferença ≥ 2★). Universo do dashboard: {n['det']} determinadas, {n['lim']} limitadas e {n['ind']} indeterminadas.</p>"
                 "<p><b>Ajuste 1:</b> nenhum valor reportado é cortado. Só limites matematicamente comprováveis entram na nota: juros sobre dívida (CVM) ≤ despesas financeiras da DRE; dívida ≤ passivo; "
                 "dívida de curto prazo ≤ passivo circulante; arrendamentos e provisões ≤ passivo residual. Na SEC não há limite superior comprovável para juros (não há total na mesma demonstração que os contenha); "
                 "a despesa líquida de juros é limite <i>inferior</i> e entra só no melhor caso. A estimativa estatística (dívida média × (taxa básica + spread)) aparece apenas como informação rotulada "
                 f"(ex.: AAPL, cobertura estimada {extra.get('aapl_cov', '—')}) e não altera nenhuma nota.</p>"},
        {"title": "2. Fontes complementares oficiais",
         "html": "<ul><li><b>SEC Financial Statement Data Sets</b> (70 trimestres, 2009–2026, 5,4 GB): índice do que está apresentado na face de cada relatório (SQLite, 1,1 GB), base da representação congelada.</li>"
                 "<li><b>CVM ITR 2011–2023</b> (3º trimestre de cada ano) para o TTM point-in-time.</li>"
                 "<li><b>CVM DFC, sublinhas:</b> juros apropriados (despesa por competência), juros pagos, compra e venda de frota (H1), variação de estoque imobiliário, aquisições, emissões sem planos de ações.</li>"
                 "<li><b>FDIC BankFind:</b> CET1 das subsidiárias bancárias, só como contexto.</li>"
                 "<li><b>Taxas básicas</b> (BCB SGS 4189; NY Fed EFFR — o FRED recusou conexões e não foi contornado): só para as estimativas informativas.</li>"
                 "<li>XBRL completo por relatório: sondado para JPM e AXP; o CET1 da holding não está em elementos padrão (JPM usa elementos próprios e eixos de entidade; AXP não marca capital), então não foi adotado.</li>"
                 "<li>Não implementados nesta etapa: DVA/DMPL (só conferência prevista), IPE da CVM (a F5 usa as aquisições da DFC), lista de regime especial do BCB, SUSEP SES (seguradoras BR mantêm a variante sem subscrição), Notes Data Sets.</li></ul>"},
        {"title": "3. Locadoras e incorporadoras (ajuste 3)",
         "html": "<p><b>H1</b>: compras e vendas de frota lançadas no CFO (IAS 7.14 / IAS 16.68A) passam para investimento; o FCF não muda (identidade testada). <b>Modelo de locação</b>: FCF de manutenção = CFO_h − D&A − SBC na consistência do FCF e na T4b; T4 sobre Σ CFO_h. "
                 "<b>Modelo de incorporação</b>: CFO_pré = CFO + máx(0, −Δestoque) (só o investimento em estoque é tratado como investimento); T4 sobre Σ CFO_pré; T4b sobre a geração de caixa ao acionista; "
                 "DL/PL e anos de estoque só informativos (sem âncora publicada adotada). Fluxos efetivos e ajustados aparecem lado a lado; trava de liquidez sobre o caixa efetivo para todas as empresas com ajuste. "
                 f"Atribuição mecânica no dashboard: {models.get('rental', 0)} locadora(s), {models.get('homebuilder', 0)} incorporadora(s).</p>"
                 "<p><b>Correção de desenho antes da calibração:</b> a fórmula simétrica CFO − Δestoque subtraía o caixa da liquidação de estoque (unidades entregues). Um teste unitário (DIRR3: linha 'Estoques' positiva com estoque do balanço crescendo, por permutas e credores de imóveis) mostrou o defeito. "
                 "A regra foi trocada pela versão assimétrica antes de qualquer backtest; a checagem de sinal contra o balanço fica no relatório de integridade.</p>"},
        {"title": "4. TTM",
         "html": "<p>Fluxos = YTD(t) + AF(t−1) − YTD(t−1), com o YTD comparativo do próprio formulário; balanço no fim do trimestre e 12 meses antes. Exigido quando o índice de arquivamentos mostra um 10-Q/ITR posterior ao último AF, com até 6 meses e entregue até D. "
                 "Campos ausentes viram intervalo (pior caso em S_inf). Emissores de 20-F/40-F usam o último AF. Entra no componente T do blend (ROIC, GP/A, ROE), DL/EBITDA, liquidez e T3b. CVM com qualquer fim de exercício.</p>"},
        {"title": "5. Mapeamento da SEC",
         "html": "<p>Representação congelada por empresa e campo: a tag apresentada na face do último relatório anual até D (FS Data Sets), dentro da taxonomia desse relatório. A mesma tag vale para todos os anos. "
                 "Ano sem ela: equivalente de classe A (descontinuação oficial) ou alternativa provadamente igual (≤ 0,5%) no mesmo período; senão lacuna. Derivações por identidade só fora do intervalo em que a tag tem valores "
                 "(conceito nunca reportado, antes da primeira ou depois da última aparição). Representação por taxonomia em trocas US-GAAP → IFRS. "
                 "<b>Correção semântica:</b> as listas de dívida da v1.0 misturavam totais com componentes (ex.: <code>ShorttermBorrowings</code> tratado como dívida de curto prazo total); na v1.1 totais e componentes são separados.</p>"},
        {"title": "6. Eventos de deterioração",
         "html": "<p>E_v1.0 recalculado com a definição original. Famílias F1 (insolvência), F2 (prejuízos recorrentes), F3 (estresse de solvência, limiar T1 do modelo), F4 (deterioração estrutural) e F5 (decisões possivelmente legítimas: "
                 "associadas a estresse, explicadas por aquisição/recompra ou não explicadas), com severidade 1–3. Desfecho primário da v1.1: evento adverso relevante = F1 ou F2/F3/F4 com severidade ≥ 2.</p>"},
        {"title": "7–8. Paridade, amostras e intervalos",
         "html": "<p>Toda taxa traz empresas, avaliações, IC de Wilson e IC por bootstrap de empresa. Logística com erro-padrão por cluster de empresa e teste de equivalência (TOST, margem de razão de chances 0,67–1,5). "
                 "Decomposição da diferença BR−EUA em composição (modelo, setor comum, porte, ano) e resíduo. Recortes por país, modelo, setor, período, determinação e confiança; amostras restritas (só determinadas, só categoria A no BR, porte ≥ US$ 100 mi em PPC).</p>"},
        {"title": "9. Baseline e regras de mudança",
         "html": "<p>Nenhum peso, âncora ou corte dos modelos da v1.0 mudou. Parâmetros novos (lista de limites comprováveis, limiar de 30% de atribuição setorial, trava de liquidez, severidades, taxonomia setorial) foram fixados antes dos testes. "
                 "Escada de atribuição L1–L5 isola o efeito de cada bloco.</p>"},
        {"title": "10. Validação independente",
         "html": "<p>Janela de teste lacrada no código até o congelamento (commit local + tag com metas pré-registradas). Depois: replicação rotulada (D 2019–2022, não é fora da amostra), grupo nunca avaliado (holdings bancárias dos EUA) "
                 "e foto prospectiva de todo o universo de validação na data do congelamento, com leituras em 12, 24 e 36 meses.</p>"},
    ]
    return {"changes": changes, **extra}


def write(extra: dict) -> None:
    (OUT_DIR / "v11_notes.json").write_text(json.dumps(build(extra), ensure_ascii=False, indent=1), encoding="utf-8")


def compose() -> dict:
    """Summary, comments and limitations with the computed numbers (calibration, replication, banks, selfcheck)."""
    def j(name):
        p = OUT_DIR / name
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {}
    cal, rep, banks, sc, pros = j("results_v11_cal.json"), j("results_v11_rep.json"), j("results_v11_banks.json"), j("selfcheck_v11.json"), j("results_v11_prospective.json")
    snap = json.loads((OUT_DIR / "snapshot_v11.json").read_text(encoding="utf-8"))["companies"]
    v10 = json.loads((OUT_DIR.parent / "baseline" / "v1.0" / ".cache" / "fundamentals" / "out" / "snapshot.json").read_text(encoding="utf-8"))["companies"]
    lad = lambda res, s: {r["spec"]: r for r in res.get("ladder", [])}.get(s, {})

    def rates(res, spec, oc):
        t = {int(r["rating"]): r for r in res.get("tables", {}).get(spec, {}).get(oc, [])}
        return " · ".join(f"{k}★ {_pct(t[k]['rate'])}" for k in sorted(t))
    changed = sum(1 for t, r in snap.items() if r.get("base_model") != "not_company" and str(v10.get(t, {}).get("rating")) != str(r["versions"]["L5"].get("rating")))
    ce = rep.get("criteria_eval", {})
    passed = [k for k, v in ce.items() if v.get("pass")]
    failed = [k for k, v in ce.items() if not v.get("pass")]
    l0 = {int(r["rating"]): r for r in rep.get("L0_event", [])}
    summary = [
        f"<b>Avanços.</b> Na replicação (D 2019–2022, rotulada como não fora da amostra), a v1.1 ordena o desfecho original E_v1.0 assim: {rates(rep, 'L5', 'event')} "
        f"(v1.0 arquivada: " + " · ".join(f"{k}★ {_pct(l0[k]['rate'])}" for k in sorted(l0)) + "). "
        f"O desfecho primário novo (evento adverso relevante) fica em {rates(rep, 'L5', 'adverse')}. "
        f"Spearman com o ROIC futuro: {rep.get('spearman', {}).get('L5', {}).get('rho', float('nan')):.3f} (v1.0 {rep.get('L0_spearman', {}).get('rho', float('nan')):.3f}).",
        f"<b>Critérios pré-registrados (replicação):</b> atendidos {', '.join(passed) or 'nenhum'}; não atendidos {', '.join(failed) or 'nenhum'}.",
        f"<b>Classificações.</b> {changed} ativos do dashboard mudaram de estrela em relação à v1.0. As mudanças vêm principalmente do TTM (dados de 12 meses), da regra de juros sem limite comprovável na SEC (ajuste 1), da harmonização de arrendamentos (H2), dos modelos de locação e incorporação e da consistência de capital (NU e BRBI11 passam a N/A).",
        f"<b>Regressões e pontos de atenção.</b> Mais notas 'limitadas por dados' ou 'Indeterminadas' em empresas sem despesa de juros no XBRL (AAPL, NOW, MELI e outras) e quando o 10-Q omite componentes do balanço; JPM, AXP, NU e BRBI11 sem capital consolidado da holding; paridade entre modelos setoriais ainda não demonstrada; a amostra setorial (locadoras e incorporadoras) é pequena.",
        f"<b>Validação independente.</b> A única avaliação totalmente fora da amostra é a prospectiva: {pros.get('companies', '—')} empresas com notas gravadas em {pros.get('D', '—')}, leituras em 12, 24 e 36 meses.",
    ]
    comments = ["As etapas L1–L5 mostram onde cada mudança aconteceu: L1 isola o pipeline 1.1 (dados), L2 o TTM, L3 os três estados com limites comprováveis, L4 a harmonização e L5 os modelos setoriais."]
    sel = []
    for k in ("G2-tag", "G2-pres", "G3"):
        x = sc.get(k, {})
        if x:
            sel.append(f"{k}: {len(x.get('violations', []))} violação(ões) e {len(x.get('limit_cases', []))} caso(s)-limite em {x.get('tests')} testes")
    selfcheck_comments = ["; ".join(sel) + ".",
                          "G2-tag e G2-apresentação: casos-limite são remoções da primeira/última aparição de uma tag (continuidade temporal) ou de todos os fatos de uma tag (indistinguível de nunca a ter reportado ou de uma inconsistência entre FS Data Sets e company facts). "
                          "G3: as violações remanescentes são remoções do passivo de arrendamento operacional com efeito ≤ 0,3 ponto e sem troca de estrela (interação de limites com indicadores relativos)."]
    limitations = [
        "A janela 2019–2022 já tinha sido vista na v1.0: os resultados de replicação não são avaliação fora da amostra. A validação plenamente independente é a prospectiva (36 meses).",
        "O desfecho primário novo (evento adverso relevante) e a decomposição F1–F5 foram definidos depois de ver os resultados da v1.0; por isso só a prospectiva os valida.",
        "Na SEC não há limite superior comprovável para juros quando a empresa deixa de marcar a despesa; essas notas ficam limitadas ou indeterminadas (ex.: AAPL, NOW, MELI). A estimativa estatística aparece só como informação.",
        "Capital regulatório: só a holding consolidada conta. JPM e AXP não marcam o CET1 da holding em elementos padrão; NU e BRBI11 só têm dado de conglomerado não comprovadamente da entidade avaliada: ficam N/A. Holdings bancárias dos EUA com dado padrão são poucas (grupo novo com amostra pequena).",
        "Inconsistências entre as duas fontes oficiais da SEC (FS Data Sets × company facts) existem (ex.: ORCL, LLY); a regra adotada privilegia a apresentação quando há fatos e registra o resto como caso-limite.",
        "TTM: quando o 10-Q/ITR omite componentes que o 10-K/DFP traz, o campo vira intervalo; o H2 (arrendamento operacional) não é aplicado no TTM sem o passivo trimestral.",
        "Modelos de locação e incorporação: amostras pequenas (dezenas de empresas); DL/PL e anos de estoque ficaram só informativos por falta de âncoras publicadas adotáveis; distratos não são estruturados.",
        "Não implementados nesta etapa: DVA/DMPL, IPE, regime especial do BCB, SUSEP SES (seguradoras BR seguem na variante sem subscrição), Notes Data Sets da SEC.",
        "Paridade entre modelos (utilities, bancos, seguradoras × Geral) não foi demonstrada; a paridade entre países passou no teste de equivalência na calibração.",
        "Desvios do plano: a regra de CFO_pré das incorporadoras foi corrigida antes da calibração (versão assimétrica); vários ajustes de pipeline da SEC (taxonomia, apresentação com fatos, estrutura da dívida, limites do arrendamento) foram feitos antes do congelamento, guiados pelos testes de propriedade, e estão listados neste relatório.",
    ]
    return {"summary": summary, "changes_comments": comments, "selfcheck_comments": selfcheck_comments, "limitations": limitations}
