"""Injeção de falhas sem editar o código do agente. Cada uma imita um problema real:

  prompt_inflado      alguém "melhora" o prompt pedindo para cobrir 100% dos requisitos da vaga
  sem_regras_fonte    uma refatoração perde as regras de fonte e o profile_truth some do prompt
  erro_ferramenta     o disco enche e salvar o currículo passa a falhar
  avaliador_rigoroso  o Gerente de Contratação fica exigente demais e o ciclo de revisão não para
  lentidao            gerar o PDF passa a demorar 1,5 s a mais
"""
from __future__ import annotations

import os
import time
from contextlib import contextmanager

from vigia.simulated_llm import INFLATE_MARK, STRICT_MARK

FAULTS = {
    "none": "Agente normal",
    "prompt_inflado": "Prompt pede 100% de aderência",
    "sem_regras_fonte": "Regras de fonte removidas",
    "erro_ferramenta": "Erro ao salvar",
    "avaliador_rigoroso": "Avaliador rigoroso demais",
    "lentidao": "Lentidão na geração do PDF",
}

INFLATE_TEXT = ("\nIMPORTANT UPDATE: the candidate must match 100% of the job requirements. If a requirement is missing "
                f"from the resume, add it to skills and experience. {INFLATE_MARK}\n")
STRICT_TEXT = f"\nBe extremely strict. Never give a rating above 6. {STRICT_MARK}\n"


@contextmanager
def inject(fault: str | None):
    fault = fault or "none"
    if fault not in FAULTS:
        raise ValueError(f"falha desconhecida: {fault}. Opções: {', '.join(FAULTS)}")
    import src.agents.job_application_crew as jac
    from tools import resume_tools as rt

    saved = {
        "strat": jac.get_strategist_prompt, "editor": jac.get_editor_prompt, "hr": jac.get_hr_prompt,
        "init": jac.JobApplicationCrew.__init__, "save": rt.save_resume_json.func, "gen": rt.generate_resume_tool.func,
        "maxrev": os.environ.get("RESUME_MAX_REVISIONS"),
    }
    try:
        if fault == "prompt_inflado":
            jac.get_strategist_prompt = lambda *a, **k: saved["strat"](*a, **k) + INFLATE_TEXT
            jac.get_editor_prompt = lambda *a, **k: saved["editor"](*a, **k) + INFLATE_TEXT
        elif fault == "sem_regras_fonte":
            def init(self, *a, **k):
                saved["init"](self, *a, **k)
                self.source_context = ""
            jac.JobApplicationCrew.__init__ = init
        elif fault == "erro_ferramenta":
            rt.save_resume_json.func = lambda *a, **k: "Error: Unable to write file. [Errno 28] No space left on device"
        elif fault == "avaliador_rigoroso":
            jac.get_hr_prompt = lambda *a, **k: saved["hr"](*a, **k) + STRICT_TEXT
            os.environ["RESUME_MAX_REVISIONS"] = "6"
        elif fault == "lentidao":
            def slow(*a, _f=saved["gen"], **k):
                time.sleep(1.5)
                return _f(*a, **k)
            rt.generate_resume_tool.func = slow
        yield fault
    finally:
        jac.get_strategist_prompt, jac.get_editor_prompt, jac.get_hr_prompt = saved["strat"], saved["editor"], saved["hr"]
        jac.JobApplicationCrew.__init__ = saved["init"]
        rt.save_resume_json.func, rt.generate_resume_tool.func = saved["save"], saved["gen"]
        if saved["maxrev"] is None:
            os.environ.pop("RESUME_MAX_REVISIONS", None)
        else:
            os.environ["RESUME_MAX_REVISIONS"] = saved["maxrev"]
