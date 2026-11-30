"""Linha de comando do Vigia.

  python -m vigia eval        roda a prova (10 casos) e aplica o gate de regressão
  python -m vigia traffic     simula uso real (pessoas e vagas sorteadas), com ou sem falha
  python -m vigia monitor     lê os traces de produção e dispara alertas
  python -m vigia dashboard   gera reports/index.html
  python -m vigia gerar       roda o agente original para uma pessoa e uma vaga, com tracing ligado
  python -m vigia demo        roteiro completo para a apresentação
  python -m vigia app         aplicação ao vivo: acompanhar e testar os agentes em tempo real
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from vigia.chaos import FAULTS

ROOT = Path(__file__).resolve().parents[1]
MONITOR_DIR = ROOT / "data" / "vigia_monitor"

FMT = {
    "taxa_sucesso": lambda v: f"{v*100:.1f}%", "cobertura_media": lambda v: f"{v*100:.1f}%",
    "aproveitamento_medio": lambda v: f"{v*100:.1f}%", "taxa_erro_ferramenta": lambda v: f"{v*100:.1f}%",
    "custo_por_curriculo_usd": lambda v: f"US$ {v:.4f}",
}


def _fmt(k, v):
    return FMT.get(k, lambda x: str(x))(v)


def _otlp(args):
    if getattr(args, "phoenix", False):
        os.environ.setdefault("VIGIA_OTLP_ENDPOINT", "http://localhost:6006/v1/traces")


def cmd_eval(args) -> int:
    _otlp(args)
    from vigia import regression
    from vigia.runner import run_suite

    ids = args.cases.split(",") if args.cases else None
    print(f"\n▶ Avaliação  falha={args.fault}  rótulo={args.label}")
    res = run_suite(fault=args.fault, label=args.label, ids=ids)
    m = res["metrics"]
    print(f"\n  modelo={res['llm']}  juiz={res['judge']}  rodada={res['run_id']}")
    for k in ("taxa_sucesso", "curriculos_com_invencao", "vazamentos", "confirmacoes_falsas", "cobertura_media",
              "aproveitamento_medio", "nota_interna_media", "nota_juiz_media", "inflacao_nota", "revisoes_media",
              "latencia_p95_ms", "tokens_por_curriculo", "custo_por_curriculo_usd", "taxa_erro_ferramenta"):
        print(f"  {k:28} {_fmt(k, m[k])}")
    if args.save_baseline:
        regression.save_baseline(res)
        print("\n  ✓ salvo como baseline em evals/baseline.json")
        return 0
    base = regression.load_baseline()
    if ids:
        print("\n  (rodada parcial: o gate de regressão só vale para o dataset completo)")
        return 0
    if not base:
        print("\n  (sem baseline: rode com --save-baseline na primeira vez)")
        return 0
    if base.get("llm") != res["llm"]:
        print(f"\n  (baseline foi medida com modelo '{base.get('llm')}', esta rodada usa '{res['llm']}': sem gate."
              " Gere uma baseline própria com --save-baseline)")
        return 0
    gate = regression.compare(m, base["metrics"])
    res["gate"] = gate
    res["baseline_run"] = base["run_id"]
    (ROOT / "runs" / f"{res['run_id']}.json").write_text(json.dumps(res, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    print(f"\n  Gate de regressão vs {base['run_id']}: {'APROVADO' if gate['aprovado'] else 'REPROVADO'}")
    for c in gate["checks"]:
        if not c["ok"]:
            print(f"    ✗ {c['metrica']}: {c['atual']} (baseline {c['baseline']}, limite {c['limite']})")
    return 0 if gate["aprovado"] or not args.gate else 1


def cmd_traffic(args) -> int:
    _otlp(args)
    from vigia.runner import run_traffic

    print(f"\n▶ Tráfego simulado: {args.n} conversas  falha={args.fault}")
    f = run_traffic(args.n, args.fault, seed=args.seed)
    print(f"\n  traces em {f.relative_to(ROOT)}")
    return 0


def cmd_monitor(args) -> int:
    from vigia.monitor import evaluate, notify

    files = [Path(f) for f in args.files] if args.files else sorted((ROOT / "data" / "vigia_traces").glob("prod-*.jsonl"))[-1:]
    if not files:
        print("Nenhum trace de produção. Rode antes: python -m vigia traffic")
        return 1
    rep = evaluate(files)
    MONITOR_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    (MONITOR_DIR / f"monitor-{stamp}.json").write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
    notify(rep)
    m = rep["metricas"]
    print(f"\n▶ Monitor: {m['curriculos']} currículos em {', '.join(rep['arquivos'])}")
    for k, v in m.items():
        print(f"  {k:26} {v}")
    if not rep["alertas"]:
        print("\n  ✓ Nenhum alerta.")
    for a in rep["alertas"]:
        print(f"\n  🔔 [{a['severidade'].upper()}] {a['titulo']}: {a['metrica']} = {a['valor']} (limite {a['limite']})")
        print(f"     dica: {a['dica']}")
        for e in a["exemplos"][:2]:
            print(f"     ex.: trace {e['trace_id'][:16]}…  {e['input']}  revisões={e['revisoes']}  {e['erro'] or ''}")
    crit = any(a["severidade"] == "critico" for a in rep["alertas"])
    return 2 if crit and args.fail_on_critical else 0


def cmd_dashboard(args) -> int:
    from vigia.dashboard import build

    out = build()
    print(f"\n✓ Dashboard gerado: {out.relative_to(ROOT)} (abra no navegador)")
    return 0


def cmd_gerar(args) -> int:
    _otlp(args)
    from vigia import tracing
    from vigia.runner import TRACES_DIR, run_case

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    tracing.setup(TRACES_DIR / f"gerar-{stamp}.jsonl")
    case = {"id": "G01", "persona": args.persona, "vaga": args.vaga, "idioma": args.lang, "requisitos": [], "proibidos": []}
    from vigia.terms import terms_in
    case["requisitos"] = terms_in((ROOT / "evals" / "vagas" / f"{args.vaga}.md").read_text(encoding="utf-8"))
    r = run_case(case, run_id=f"gerar-{stamp}", fault="none", online=True)
    tracing.flush()
    print(f"\n  currículo em outputs/vigia/gerar-{stamp}/G01/  nota interna {r['nota_interna']}  juiz {r['judge']['nota']}")
    print(f"  invenções: {[f['item'] for f in r['eval']['invencoes']] or 'nenhuma'}  vazamentos: {r['eval']['vazamentos'] or 'nenhum'}")
    return 0


def cmd_app(args) -> int:
    from vigia.live import serve

    serve(port=args.port, host=args.host, open_browser=not args.no_browser)
    return 0


def cmd_demo(args) -> int:
    """Roteiro da demo: baseline, 4 falhas com gate, tráfego normal e com loop, monitor e dashboard."""
    os.environ.setdefault("SIM_LATENCY_SCALE", "0.3")
    steps = [(["eval", "--label", "demo-normal"], "1. Prova com o agente normal")]
    for f in ("prompt_inflado", "sem_regras_fonte", "erro_ferramenta", "avaliador_rigoroso", "lentidao"):
        steps.append((["eval", "--fault", f, "--label", f"demo-{f}"], f"Prova com falha: {FAULTS[f]}"))
    steps += [(["traffic", "--n", "20"], "Uso normal"), (["monitor"], "Monitor sem falha"),
              (["traffic", "--n", "20", "--fault", "sem_regras_fonte"], "Uso com regras de fonte perdidas"), (["monitor"], "Monitor"),
              (["traffic", "--n", "20", "--fault", "avaliador_rigoroso"], "Uso com avaliador rigoroso"), (["monitor"], "Monitor"),
              (["dashboard"], "Dashboard")]
    for argv, title in steps:
        print("\n" + "=" * 70 + f"\n{title}\n" + "=" * 70)
        main(argv)
    return 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="vigia", description="Avaliação, observabilidade e monitoramento do Agente da Meia-Idade")
    sub = p.add_subparsers(dest="cmd", required=True)
    e = sub.add_parser("eval", help="roda a prova e aplica o gate de regressão")
    e.add_argument("--fault", default="none", choices=list(FAULTS))
    e.add_argument("--label", default="manual")
    e.add_argument("--cases", help="ex.: C01,C06")
    e.add_argument("--save-baseline", action="store_true")
    e.add_argument("--gate", action="store_true", help="sai com código 1 se o gate reprovar (usado no CI)")
    e.add_argument("--phoenix", action="store_true", help="envia os traces ao Phoenix local")
    t = sub.add_parser("traffic", help="simula tráfego de produção")
    t.add_argument("--n", type=int, default=20)
    t.add_argument("--fault", default="none", choices=list(FAULTS))
    t.add_argument("--seed", type=int, default=7)
    t.add_argument("--phoenix", action="store_true")
    mo = sub.add_parser("monitor", help="analisa traces de produção e dispara alertas")
    mo.add_argument("files", nargs="*")
    mo.add_argument("--fail-on-critical", action="store_true")
    sub.add_parser("dashboard", help="gera reports/index.html")
    c = sub.add_parser("gerar", help="roda o agente para uma pessoa e uma vaga, com tracing ligado")
    c.add_argument("--persona", default="ana_souza")
    c.add_argument("--vaga", default="engenharia_dados_pleno")
    c.add_argument("--lang", default="pt-BR")
    c.add_argument("--phoenix", action="store_true")
    sub.add_parser("demo", help="roteiro completo da apresentação")
    ap = sub.add_parser("app", help="aplicação ao vivo em http://localhost:8000")
    ap.add_argument("--port", type=int, default=8000)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    return {"eval": cmd_eval, "traffic": cmd_traffic, "monitor": cmd_monitor, "dashboard": cmd_dashboard,
            "gerar": cmd_gerar, "demo": cmd_demo, "app": cmd_app}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
