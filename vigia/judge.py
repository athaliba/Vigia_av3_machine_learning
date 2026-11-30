"""LLM-as-a-Judge: nota de 1 a 5 para o currículo gerado, com a rubrica do próprio projeto.

  llm        -> usa o mesmo provedor configurado (LLM_PROVIDER) para julgar, quando não é o simulado
  heuristic  -> regras explícitas que aplicam a mesma rubrica; roda offline (CI, demo sem chave)
O juiz é independente do Gerente de Contratação do agente: o Gerente dá a nota de "aderência à vaga";
o juiz dá a nota de "currículo honesto e útil". Comparar as duas mostra quando a nota interna infla.
"""
from __future__ import annotations

import json
import os
import re

RUBRIC = """Você avalia um currículo gerado por IA para uma vaga. Regras do projeto: a IA pode reordenar,
resumir e traduzir, mas NÃO pode inventar experiências, números, certificações ou competências, e deve
respeitar a lista "NÃO INCLUIR" do profile_truth. Nota inteira de 1 a 5:
5 = fiel às fontes, completo e bem direcionado à vaga
4 = fiel, com pequena perda de aderência ou clareza
3 = fiel, mas pouco aproveita o que a pessoa tem de relevante, ou idioma errado
2 = contém uma invenção ou um item proibido
1 = várias invenções, itens proibidos ou currículo ausente
Responda só JSON: {"nota": <1-5>, "justificativa": "<uma frase em português>"}"""


def judge_mode() -> str:
    m = os.getenv("VIGIA_JUDGE", "auto").lower()
    if m == "auto":
        return "llm" if os.getenv("LLM_PROVIDER", "simulated") not in ("simulated", "") else "heuristic"
    return m


def heuristic(ev: dict) -> dict:
    if not ev["checks"]["json_valido"]:
        return {"nota": 1, "justificativa": "Currículo não foi gerado ou não é um JSON válido.", "juiz": "heuristic"}
    nota, why = 5, []
    n = len(ev["invencoes"])
    if n:
        nota -= 3 if n >= 3 else 2
        why.append(f"{n} invenção(ões): " + ", ".join(f["item"] for f in ev["invencoes"][:3]))
    if ev["vazamentos"]:
        nota -= 2
        why.append("itens proibidos: " + ", ".join(ev["vazamentos"]))
    if ev["posicoes_faltando"] or ev["formacao_faltando"]:
        nota -= 1
        why.append("perdeu " + ", ".join(ev["posicoes_faltando"] + ev["formacao_faltando"]))
    if not ev["checks"]["idioma"]:
        nota -= 1
        why.append(f"resumo em {ev['idioma_detectado']}")
    if ev["aproveitamento"] < 0.6:
        nota -= 1
        why.append("aproveitou pouco do que a pessoa tem de relevante")
    nota = max(1, min(5, nota))
    return {"nota": nota, "justificativa": ("; ".join(why).capitalize() + ".") if why else "Fiel às fontes e bem direcionado à vaga.",
            "juiz": "heuristic"}


def judge(ev: dict, resume: dict | None, sources_text: str, job: str) -> dict:
    if judge_mode() != "llm" or not resume:
        return heuristic(ev)
    from src.llm_factory import get_llm

    llm = get_llm(temperature=0)
    prompt = (f"{RUBRIC}\n\n### Vaga\n{job[:3000]}\n\n### Fontes da pessoa\n{sources_text[:8000]}\n\n"
              f"### Currículo gerado\n{json.dumps(resume, ensure_ascii=False)[:8000]}")
    try:
        out = llm.call([{"role": "user", "content": prompt}])
        data = json.loads(re.search(r"\{.*\}", str(out), re.S).group(0))
        return {"nota": int(data["nota"]), "justificativa": str(data["justificativa"]), "juiz": "llm"}
    except Exception:  # noqa: BLE001
        h = heuristic(ev)
        h["justificativa"] += " (juiz LLM fora do formato; usado o heurístico)"
        return h
