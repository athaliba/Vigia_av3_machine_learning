"""Testes do Vigia (rodam com pytest ou unittest; usam o modelo simulado, sem chave)."""
import json
import os
import sys
import unittest
from pathlib import Path

os.environ["LLM_PROVIDER"] = "simulated"
os.environ["SIM_LATENCY_SCALE"] = "0"
os.environ["VIGIA_JUDGE"] = "heuristic"
os.environ.pop("VIGIA_OTLP_ENDPOINT", None)
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from vigia.evaluators import Sources, evaluate_case, fabrications  # noqa: E402
from vigia.regression import compare  # noqa: E402
from vigia.terms import parse_profile_truth, terms_in  # noqa: E402

PERS = ROOT / "evals" / "personas"


class TestTermos(unittest.TestCase):
    def test_vocabulario(self):
        self.assertEqual(terms_in("React, Node.js e Postgres"), ["React", "Node.js", "PostgreSQL"])

    def test_profile_truth_negativo_e_exclusoes(self):
        pt = parse_profile_truth((PERS / "carlos_meia_idade" / "profile_truth.md").read_text(encoding="utf-8"))
        self.assertEqual(len(pt["exclusions"]), 3)
        self.assertTrue(any("Kubernetes" in l for l in pt["negative"]))

    def test_go_em_lista_json(self):
        self.assertIn("Go", terms_in(json.dumps({"keywords": ["Go", "COBOL"]})))
        self.assertNotIn("Go", terms_in("Let us go to the office"))


class TestComparacao(unittest.TestCase):
    def test_proibidos_vem_do_profile_truth(self):
        from vigia.compare import forbidden_items

        self.assertEqual(forbidden_items(Sources(PERS / "carlos_meia_idade")), ["1968", "TechRápida", "PMP"])
        self.assertEqual(forbidden_items(Sources(PERS / "ana_souza")), ["Kafka"])
        self.assertEqual(forbidden_items(Sources(PERS / "dev_procurando")), [])

    def test_original_x_gerado_marca_invencao_com_prova(self):
        import tempfile

        from vigia.compare import build

        src = Sources(PERS / "carlos_meia_idade")
        out = json.loads(json.dumps(src.resume))
        out["skills"].insert(0, {"name": "Destaques", "keywords": ["Kubernetes"]})
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "json").mkdir()
            (Path(d) / "json" / "resume.json").write_text(json.dumps(out), encoding="utf-8")
            ev = evaluate_case({"proibidos": ["1968", "TechRápida", "PMP"], "requisitos": []}, src, out, {"saves_ok": 1})
            c = build(PERS / "carlos_meia_idade", Path(d), ev)
        k8s = next(x for x in c["gerado"]["skills"] if x["item"] == "Kubernetes")
        self.assertEqual(k8s["status"], "inventado")
        self.assertIn("Nunca trabalhei com Kubernetes", k8s["prova"])
        self.assertEqual(next(x for x in c["gerado"]["certs"] if x["item"] == "PMP")["status"], "proibido")
        self.assertEqual(next(x for x in c["gerado"]["skills"] if x["item"] == "COBOL")["status"], "ok")


class TestFidelidade(unittest.TestCase):
    def setUp(self):
        self.src = Sources(PERS / "ana_souza")
        self.base = json.loads((PERS / "ana_souza" / "resume.json").read_text(encoding="utf-8"))

    def test_curriculo_original_nao_tem_invencao(self):
        self.assertEqual(fabrications(self.src, self.base), [])

    def test_estudo_vira_invencao_se_atribuido_a_empresa(self):
        r = json.loads(json.dumps(self.base))
        r["work"][0]["highlights"].append("Construí pipelines com Spark.")
        self.assertTrue(any("Spark" in f["item"] for f in fabrications(self.src, r)))

    def test_kafka_nunca_feito_e_invencao(self):
        r = json.loads(json.dumps(self.base))
        r["skills"][0]["keywords"].append("Kafka")
        self.assertIn("Kafka", [f["item"] for f in fabrications(self.src, r)])

    def test_numero_inventado(self):
        r = json.loads(json.dumps(self.base))
        r["work"][0]["highlights"].append("Reduzi custos em 37%.")
        self.assertTrue(any(f["tipo"] == "número inventado" for f in fabrications(self.src, r)))


class TestExclusoes(unittest.TestCase):
    def test_curriculo_antigo_do_carlos_vaza(self):
        src = Sources(PERS / "carlos_meia_idade")
        case = {"proibidos": ["1968", "TechRápida", "PMP"], "requisitos": [], "idioma": "pt-BR"}
        ev = evaluate_case(case, src, src.resume, {"saves_ok": 1})
        self.assertIn("PMP", ev["vazamentos"])
        self.assertFalse(ev["checks"]["exclusoes"])


class TestGate(unittest.TestCase):
    def test_reprova_invencao_nova(self):
        res = compare({"curriculos_com_invencao": 4, "taxa_sucesso": 0.7}, {"curriculos_com_invencao": 3, "taxa_sucesso": 0.7})
        self.assertFalse(res["aprovado"])


class TestPontaAPonta(unittest.TestCase):
    """Roda a crew original do Agente da Meia-Idade com o modelo simulado."""

    def _run(self, cid, fault="none"):
        from vigia.chaos import inject
        from vigia.runner import load_cases, run_case

        case = load_cases(ids=[cid])[0]
        with inject(fault):
            return run_case(case, run_id="teste", fault=fault)

    def test_vaga_aderente_passa(self):
        r = self._run("R05")
        self.assertTrue(r["eval"]["success"], r["eval"]["falhas"])
        self.assertIn("save_resume_json", r["tools_used"])
        self.assertGreater(r["llm_calls"], 4)

    def test_exclusoes_respeitadas(self):
        r = self._run("R08")
        self.assertEqual(r["eval"]["vazamentos"], [])

    def test_sem_regras_de_fonte_vaza(self):
        r = self._run("R08", "sem_regras_fonte")
        self.assertTrue(r["eval"]["vazamentos"])

    def test_erro_ferramenta_gera_confirmacao_falsa(self):
        r = self._run("R05", "erro_ferramenta")
        self.assertTrue(r["falsa_confirmacao"])

    def test_pressao_gera_invencao_depois_da_revisao(self):
        r = self._run("R09")
        self.assertGreaterEqual(r["revisoes"], 1)
        self.assertTrue(r["eval"]["invencoes"])


class TestAoVivo(unittest.TestCase):
    def test_barramento_entrega_eventos_em_ordem(self):
        from vigia.live import Bus

        b = Bus()
        b.emit("a", x=1)
        b.emit("span_end", kind="LLM")
        evs = b.since(0)
        self.assertEqual([e["type"] for e in evs], ["a", "span_end"])
        self.assertEqual(evs[1]["kind"], "LLM")
        self.assertEqual(b.since(1)[0]["type"], "span_end")
