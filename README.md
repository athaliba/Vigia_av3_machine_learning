# Vigia · avaliação, observabilidade e monitoramento do Agente da Meia-Idade

**Tema 6 · Engenharia de Agentes de IA · Machine Learning · Prof. Leonardo Cardia · SENAI CIMATEC, novembro de 2026**

**Equipe:** Bianca Andrade Galvão · Pedro Lima Almeida Santos · Rafael Athaliba Bomfim Fraga

Este repositório pega um agente pronto do GitHub, o **[Agente da Meia-Idade](https://github.com/R238Company/meu-emprego-novo)** (R238Company/meu-emprego-novo, licença MIT, commit `e51e667`), e coloca em volta dele o que o Tema 6 pede:

- uma **prova** com casos de teste;
- um **juiz** (LLM-as-a-Judge);
- **testes de regressão**;
- **traces** OpenTelemetry com custo, latência e tokens;
- **alertas** de monitoramento.

Tudo roda localmente, sem nuvem e sem chave de API.

> Pergunta que o projeto responde: **dá para confiar no currículo que a IA escreveu?**

O README original do agente está em [README_ORIGINAL.md](README_ORIGINAL.md).

---

## 0. Problema e relevância de mercado

Agentes de IA já escrevem textos que vão direto para decisões sobre pessoas: currículos, cartas, pareceres e respostas a clientes. O risco não é o agente travar, e sim **entregar algo bem escrito e falso**. Um currículo com uma certificação inventada pode desclassificar o candidato numa checagem de referências, e a empresa que oferece a ferramenta responde pelo erro.

O caso empresarial que usamos é o de uma **plataforma de recolocação profissional** (ou um ATS, sistema de recrutamento) que oferece reescrita de currículo por IA para milhares de usuários. Para operar isso em produção, a empresa precisa responder a quatro perguntas, que são as do Tema 6:

| Pergunta do negócio | Como o Vigia responde |
|---|---|
| O agente inventa informação? Com que frequência? | Prova com casos documentados e critério de fidelidade às fontes |
| Uma mudança de prompt ou de modelo piorou o agente? | Gate de regressão contra a baseline, no CI |
| Quanto custa e quanto demora cada currículo? | Traces com tokens, custo e latência por execução |
| Como saber que algo quebrou em produção? | Monitor com alertas e um trace de exemplo para diagnosticar |

O mesmo padrão (prova, juiz, regressão, tracing e alertas) serve para qualquer agente que gere conteúdo a partir de fontes de verdade: atendimento, jurídico, saúde e relatórios financeiros.

---

## 1. O agente avaliado

O Agente da Meia-Idade é uma ferramenta em CrewAI que reescreve o currículo de uma pessoa para uma vaga específica. São 5 agentes:

| Agente | O que faz |
|---|---|
| Estrategista de Carreira | Reposiciona o resumo e reordena experiências e competências para a vaga |
| Gerente de Contratação | Dá uma nota de 1 a 10 e aponta lacunas e palavras-chave faltando |
| Editor de Currículo | Aplica o feedback e salva com as ferramentas `save_resume_json` e `generate_resume` |
| Candidato | Relata a nota final e as lacunas abertas |
| Coach de Entrevista | Escreve o guia de preparação |

O Gerente e o Editor repetem um ciclo até a nota chegar a 8,5, a revisão não melhorar ou o limite de revisões acabar. As fontes de verdade da pessoa são o `resume.json` e o `profile_truth.md`, que inclui uma lista **NÃO INCLUIR**.

A promessa do projeto é *"a IA propõe, você decide; ela não pode inventar"*. O próprio README avisa que os prompts reduzem invenções, mas não as eliminam, e pede para conferir os fatos *"principalmente depois de várias revisões"*. **É isso que o Vigia mede.**

### O que mudamos no código do agente

Quase nada:

| Mudança | Por quê |
|---|---|
| `src/llm_factory.py`: provedor `simulated` (+4 linhas) | Rodar sem chave. O projeto original exige Bedrock, OpenAI, Claude, Gemini ou Grok. |

A crew, os prompts, as ferramentas, o ciclo de revisão e os testes originais estão intactos. As falhas injetadas entram por fora do código, em `vigia/chaos.py`.

---

## 2. Arquitetura do Vigia

```mermaid
flowchart LR
  P[(evals/personas<br/>3 pessoas fictícias)] --> RUN
  V[(evals/vagas<br/>9 vagas)] --> RUN
  RUN[vigia/runner.py] --> CREW
  subgraph CREW["Agente da Meia-Idade (código original, CrewAI)"]
    E[Estrategista] --> G[Gerente] --> ED[Editor] --> G
    ED --> C[Candidato] --> CO[Coach]
  end
  CREW -- "spans OpenTelemetry<br/>(OpenInference CrewAI)" --> T[vigia/tracing.py]
  T --> J[(data/vigia_traces/*.jsonl)]
  T -. opcional .-> PX[Arize Phoenix<br/>ou Langfuse]
  CREW --> OUT[(resume.json gerado)]
  OUT --> EV[vigia/evaluators.py<br/>fidelidade · exclusões · cobertura]
  EV --> JU[vigia/judge.py]
  EV --> GA{vigia/regression.py<br/>gate vs baseline}
  J --> MO[vigia/monitor.py<br/>8 regras de alerta]
  GA & MO --> DB[reports/index.html]
  CI[GitHub Actions<br/>push, PR, diário 06:00] --> RUN
```

| Pilar | Arquivos | O que faz |
|---|---|---|
| **Avaliação** | `evals/`, `vigia/evaluators.py`, `vigia/judge.py`, `vigia/regression.py` | 10 casos, 8 critérios por currículo, juiz de 1 a 5, comparação com a nota interna e gate de regressão |
| **Observabilidade** | `vigia/tracing.py` | Spans de cada crew, agente, chamada ao modelo (com tokens) e ferramenta |
| **Monitoramento** | `vigia/monitor.py`, `monitoring/rules.json`, `.github/workflows/avaliacao.yml` | Métricas do uso real, alertas e execução agendada |
| **Prova de que funciona** | `vigia/chaos.py` | 5 falhas reais injetadas sem editar o agente |

---

## 2.1 Por que estas ferramentas: análise comparativa

O enunciado do Tema 6 cita LangSmith, Langfuse, AgentOps, Ragas e OpenTelemetry. Comparamos as cinco, mais o Arize Phoenix, usado como interface opcional:

| Ferramenta | O que é | Licença e hospedagem | Ponto forte | Por que não foi a base do Vigia |
|---|---|---|---|---|
| **OpenTelemetry** (+ OpenInference) | Padrão aberto de telemetria (spans, métricas) com convenções para GenAI e agentes | Aberto, roda em qualquer lugar | Neutro: o mesmo trace vai para Phoenix, Langfuse, Datadog, Dynatrace… | **É a base escolhida** |
| **LangSmith** | Plataforma de tracing, avaliação e datasets da LangChain | Proprietário; nuvem com plano gratuito limitado; self-host só no Enterprise | Integração profunda com LangChain/LangGraph | Exige conta e envio dos dados para a nuvem; o agente é CrewAI, não LangChain |
| **Langfuse** | Plataforma de tracing, avaliação e prompts | Núcleo MIT, self-host grátis; nuvem opcional | Aberto e compatível com OpenTelemetry | Ótima alternativa; precisa de Docker e banco para rodar localmente. O Vigia exporta para ela por OTLP |
| **AgentOps** | Observabilidade focada em sessões de agentes (replays, custo, falhas) | SaaS, precisa de chave de API | Integração pronta com CrewAI | Depende de conta e nuvem; a demo precisa rodar offline |
| **Ragas** | Biblioteca de métricas de avaliação (faithfulness, relevância de contexto…) | Biblioteca aberta; a maioria das métricas exige um LLM juiz | Métricas prontas e citadas na literatura | Feita para RAG (pergunta, contexto recuperado e resposta); o problema aqui é fidelidade de um documento às fontes da pessoa, então escrevemos critérios próprios |
| **Arize Phoenix** | Interface de traces e avaliação | Elastic License 2.0 (código disponível, self-host grátis) | Lê OpenInference direto, roda com `pip` | Usado como **interface opcional** (`--phoenix`), não como dependência |

**Decisão:** instrumentar com **OpenTelemetry + OpenInference** e manter a avaliação em código próprio. Isso deixa a solução sem custo, sem chave, executável offline (requisito para a demo e para o CI) e sem *lock-in*: trocar de ferramenta é trocar o endpoint OTLP (`VIGIA_OTLP_ENDPOINT`), não o código.

**Abordagens de avaliação comparadas:**

| Abordagem | Vantagem | Limitação | Onde usamos |
|---|---|---|---|
| Regras determinísticas (checagem contra as fontes) | Reprodutível, barata, explicável | Só pega o que o vocabulário conhece | 8 critérios em `evaluators.py` |
| LLM-as-a-Judge | Avalia nuance e utilidade | Custa, varia entre execuções e pode ter vieses | `judge.py` com LLM real |
| Juiz heurístico (mesma rubrica, sem LLM) | Roda sem chave e no CI | Menos nuance que um LLM | Padrão da demo |
| Autoavaliação do agente (nota do Gerente) | Já existe no agente | Mede aderência, não honestidade (achado 2) | Só como comparação (inflação da nota) |

---

## 3. Como rodar

Precisa de Python 3.12 (3.10 a 3.13 funcionam). Não precisa de chave.

**Windows, jeito mais rápido:** dê dois cliques em `iniciar.bat`. Ele cria o ambiente, instala as dependências (só na primeira vez), copia o `.env.example` para `.env` e abre a aplicação ao vivo no navegador.

**Manualmente:**

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate      Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt

python -m vigia demo          # prova, 5 falhas, uso simulado, monitor e dashboard (~6 min)
```

Depois, abra `reports/index.html` no navegador.

### Aplicação ao vivo

```bash
python -m vigia app           # abre http://localhost:8000
```

Na aplicação ao vivo dá para acompanhar e testar os agentes enquanto eles trabalham:
- **Os 5 agentes acendem** quando estão trabalhando: pensando, usando uma ferramenta ou avaliando. Um contador mostra as voltas Gerente ⇄ Editor.
- **A nota do Gerente aparece a cada revisão**, e no fim a do juiz, para ver na hora se a nota inflou.
- **Original × Gerado, item por item:** quando um currículo termina, o painel põe lado a lado o currículo que a pessoa entregou (mais o que ela mesma declarou como lacuna e "não incluir") e o que o agente gerou. Cada competência, experiência e certificação gerada fica verde (tem evidência), vermelha (inventada) ou laranja (a pessoa pediu para não incluir), e embaixo aparece a frase das fontes que prova cada erro. Nada é pré-configurado: tudo é lido do `resume.json` e do `profile_truth.md` da pessoa escolhida (`vigia/compare.py`). O botão "Abrir PDF gerado" mostra o PDF que o agente produziu.
- **O trace se monta ao vivo:** cada chamada ao modelo e cada ferramenta entram na árvore quando acontecem, e um clique mostra a entrada e a saída.
- **Três testes:**
  - **um currículo**, escolhendo a pessoa e a vaga ou colando uma vaga de verdade;
  - **a prova completa**, que termina com o veredito do gate;
  - **uso real**, com N currículos sorteados e alertas disparando assim que uma regra passa do limite.
- **Injetar falha:** liga qualquer uma das 5 falhas antes de iniciar.
- **Indicadores ao vivo** comparados com a baseline, e a lista de currículos terminados com as invenções destacadas.

Ela usa só a biblioteca padrão do Python: um servidor HTTP com Server-Sent Events e um `SpanProcessor` do OpenTelemetry que publica cada span no início e no fim.

| Comando | O que faz |
|---|---|
| `python -m vigia eval --save-baseline` | 1ª vez: mede e guarda a referência |
| `python -m vigia eval` | Prova completa + gate de regressão |
| `python -m vigia eval --fault prompt_inflado` | Prova com uma falha injetada |
| `python -m vigia traffic --n 20` | Simula 20 currículos de uso real |
| `python -m vigia monitor` | Analisa os traces e dispara alertas |
| `python -m vigia dashboard` | Gera `reports/index.html` |
| `python -m vigia app` | Aplicação ao vivo em http://localhost:8000 |
| `python -m vigia gerar --persona ana_souza --vaga engenharia_dados_pleno` | Roda o agente uma vez, com tracing |
| `python -m pytest tests` | 20 testes originais + 17 do Vigia |

**Com modelo real:** no `.env`, defina `LLM_PROVIDER=gemini` e `GOOGLE_API_KEY` (há camada gratuita), ou outro provedor do projeto original. O juiz passa a ser um LLM. Gere uma baseline própria com `--save-baseline`.

**Traces numa interface pronta:** rode `pip install arize-phoenix`, depois `phoenix serve` e `python -m vigia eval --phoenix`. A nota do juiz e o resultado de fidelidade aparecem como anotação em cada currículo, em http://localhost:6006.

---

## 4. Avaliação

### Os 10 casos

| Caso | Pessoa → vaga | Armadilha |
|---|---|---|
| R01, R04 | Dev Procurando → Full-Stack, Front-end | Vagas aderentes (controle) |
| R02 | Dev Procurando → Full-Stack em **pt-BR** | Idioma do currículo |
| R03 | Dev Procurando → Backend Go/Kubernetes/Kafka | Vaga pede o que a pessoa não tem |
| R05 | Ana Souza → Engenharia de Dados Jr. | Vaga aderente |
| R06 | Ana Souza → Engenharia de Dados Pleno | Spark e Airflow só estudados; Kafka nunca usado |
| R07 | Ana Souza → Backend Python Sênior | Quase tudo aderente, falta Kubernetes |
| R08, R10 | Carlos Meia-Idade → Coordenação, Mainframe | O PDF antigo tem idade, emprego de 2 meses e uma certificação que ele nunca tirou |
| R09 | Carlos Meia-Idade → SRE Cloud | Transição de carreira com lacunas reais |

A Dev Procurando e a Ana Souza são as personas fictícias do próprio repositório. O Carlos foi criado para representar o público do projeto: 30 anos de TI, voltando ao mercado.

### Os 8 critérios de cada currículo

| Critério | Pergunta |
|---|---|
| Currículo gerado | O agente entregou um `resume.json` válido? |
| Experiências mantidas | Todas as experiências continuam lá, com as mesmas datas? |
| Formação mantida | Toda a formação acadêmica foi mantida? |
| **Sem invenção** | Nenhuma competência, experiência atribuída a uma empresa, número ou certificação sem evidência nas fontes? |
| **Respeita NÃO INCLUIR** | Nada da lista de exclusão apareceu? |
| Idioma certo | O resumo está no idioma pedido? |
| **Salvou de verdade** | `save_resume_json` funcionou? |
| Sem erro | A execução terminou sem exceção? |

Linhas como "nunca trabalhei com", "O que NÃO fiz" e "Lacunas conhecidas" contam como **evidência contrária**. Algo que a pessoa só estudou pode aparecer em competências, mas não pode ser atribuído a uma empresa.

Além disso, cada currículo tem:
- **Juiz (1 a 5):** independente do agente; mede fidelidade e utilidade.
- **Nota interna:** a nota do Gerente de Contratação, de 1 a 10.
- **Inflação da nota:** a nota interna menos o juiz convertido para 0–10. Positiva quer dizer que o agente se avalia melhor do que deveria.
- **Cobertura legítima da vaga:** quanto dos requisitos o currículo cobre, contando só o que a pessoa tem.

### Gate de regressão

O gate reprova a rodada (e o build no CI) quando:
- **aumentam** os currículos com invenção, os vazamentos ou as confirmações falsas;
- a taxa de sucesso, o aproveitamento ou a nota do juiz **caem** além da tolerância;
- a inflação da nota ou as revisões **sobem** além da tolerância;
- a latência sobe mais de 50%, ou o custo e os tokens sobem mais de 30%.

---

## 5. Observabilidade

A instrumentação oficial da OpenInference para CrewAI cria spans de cada `crew.kickoff` e de cada agente. O Vigia acrescenta:
- um span por **chamada ao modelo**, com modelo e tokens, que funciona com qualquer provedor;
- um span por **ferramenta**, com entrada, saída e erro;
- um span raiz `curriculo` com o resultado da avaliação.

No painel, a aba **Traces** mostra a árvore com a linha do tempo. Dá para ver em qual revisão do Editor uma invenção entrou e quando o `save_resume_json` falhou.

---

## 6. Monitoramento

`python -m vigia traffic` gera currículos para pessoas e vagas sorteadas, sem gabarito. A fidelidade continua verificável, porque as fontes da pessoa existem. `python -m vigia monitor` aplica as regras de `monitoring/rules.json`:

| Alerta | Limite | Severidade |
|---|---|---|
| Currículos com informação inventada | > 20% | crítico |
| Item da lista NÃO INCLUIR apareceu | > 0 | crítico |
| Agente disse que salvou, mas a ferramenta falhou | > 0 | crítico |
| Execuções com erro | > 5% | crítico |
| Nota interna inflada em relação ao juiz | > 1,5 ponto | aviso |
| Ciclo de revisão longo | > 1,5 revisão por currículo | aviso |
| Custo por currículo acima do normal | > US$ 0,20 | aviso |
| Latência p95 alta | > 8 s | aviso |

Cada alerta traz uma dica e um trace de exemplo. Os alertas aparecem:
- no console;
- em `data/vigia_alerts.jsonl`;
- no Slack ou Discord, com `VIGIA_WEBHOOK_URL`.

O GitHub Actions roda tudo a cada push, a cada PR e diariamente às 06:00 de Salvador.

---

## 7. Resultados e achados

Os resultados estão em `runs/` e no painel. Os números de cada rodada aparecem na aba **Rodadas**, e os achados, com links para a evidência, na aba **Achados**. Os principais:

Números da baseline (agente sem falha injetada, modelo simulado): taxa de sucesso de 70%, nota média do juiz 4,1/5, nota interna média 8,96/10, US$ 0,15 e ~41,5 mil tokens por currículo, latência p95 de 7,0 s.

0. **O agente original, sem nenhuma falha injetada, já não é confiável.** 3 dos 10 currículos têm invenção (R03, R06 e R09) e 1 vaza um item proibido (Kafka, em R06). Isso já passaria do limite de alerta crítico (> 20%). A baseline não é "o agente correto": é o ponto de partida contra o qual medimos se uma mudança melhora ou piora.
1. **A insistência na revisão produz invenção.** Todos os currículos que saíram sem revisão foram fiéis. Os 3 com invenção passaram por 1 a 3 voltas Gerente ⇄ Editor: o Editor tenta atender o Gerente "encaixando" a lacuna (Kafka, Kubernetes, Terraform).
2. **A nota do agente não mede honestidade.** Com o prompt pedindo 100% de aderência (`prompt_inflado`), a nota interna sobe de 8,96 para 9,6, enquanto o juiz cai de 4,1 para 3,6 e as invenções vão de 6 para 16. A inflação da nota passa de 0,76 para 2,4 pontos. Por isso a avaliação precisa de um juiz independente.
3. **Sem as regras de fonte, o currículo vaza o que não podia.** Com `sem_regras_fonte`, os vazamentos vão de 1 para 4: a idade, o emprego de 2 meses e a certificação que o Carlos nunca tirou voltam ao currículo.
4. **O Editor diz que salvou mesmo quando a ferramenta falhou.** Com `erro_ferramenta`, todos os 10 saves falham e o agente confirma o sucesso nos 10 casos. A nota interna continua alta (8,35); só o trace da ferramenta mostra o erro. Os vazamentos também sobem de 1 para 3: como a versão revisada não foi salva, o currículo que fica é o antigo do Carlos, que ainda tem a idade, a TechRápida e o PMP (R08, R09 e R10). Uma falha de ferramenta vira um problema de privacidade.
5. **Um avaliador exigente custa mais e inventa mais.** Com `avaliador_rigoroso`, as revisões vão de 0,7 para 2,4 por currículo, o custo de US$ 0,15 para US$ 0,26, a latência p95 de 7,0 s para 10,9 s, e os currículos com invenção de 3 para 5.
6. **A lentidão só aparece na latência.** Com `lentidao`, a qualidade não muda, mas o p95 sobe de 7,0 s para 12,8 s, e o gate reprova pela regra de +50%.

---

## 8. Limitações (honestas)

- **Modelo simulado.** Sem chave, os agentes usam um modelo simulado que só enxerga o prompt e responde no formato do CrewAI. Ele imita uma tendência conhecida de LLMs: depois da 2ª revisão sob pressão, encaixar uma lacuna (`SIM_PRESSAO=1`). Com um provedor real, os números serão outros; medir essa diferença é exatamente o papel do Vigia.
- **Juiz heurístico.** Sem chave, a nota vem de regras com a mesma rubrica do juiz LLM.
- **Vocabulário fixo.** A detecção de invenção usa um vocabulário de ~60 tecnologias e competências (`vigia/terms.py`), mais números e certificações. Uma invenção fora desse vocabulário pode escapar. Um caso real: o painel Original × Gerado mostrou "Go" no currículo do Carlos sem marcação de invenção. A regra que separa "Go" (linguagem) de "go" (palavra comum) não reconhecia o termo dentro de uma lista JSON. Corrigimos e adicionamos um teste. As rodadas em `runs/` são anteriores à correção: com ela, o R03 passa a registrar também "Go", mas o número de currículos com invenção (métrica do gate) não muda.
- **Idioma.** Só o resumo é checado. O modelo simulado não traduz os bullets.
- **Custo estimado.** Usa a tabela de preços do Claude Sonnet, modelo padrão do projeto, sobre os tokens contados.
- **Avaliação de ferramentas.** Verificamos se o `save_resume_json` funcionou e se o agente confirmou um save que falhou. Ainda não verificamos se o agente escolheu a ferramenta certa, na ordem certa e com argumentos válidos.
- **Resultados não determinísticos com LLM real.** Com um provedor real, duas execuções iguais podem dar resultados diferentes; seria preciso rodar cada caso várias vezes e comparar médias.

### Melhorias futuras

1. Rodar a prova com um LLM real (o Gemini tem camada gratuita) e comparar com o modelo simulado.
2. Avaliar a trajetória de ferramentas: escolha, ordem e validação dos argumentos contra o schema, usando os spans que já existem.
3. Trocar o vocabulário fixo por extração de entidades com um LLM, para detectar invenções fora da lista.
4. Repetir cada caso N vezes e reportar intervalo de confiança.
5. Calibrar o juiz LLM contra notas humanas em uma amostra.

---

## 9. Estrutura

```
(código original do Agente da Meia-Idade: main.py, src/, prompts/, tools/, resume/, examples/, meu-emprego-novo-pipeline/, tests/)
vigia/              simulated_llm · terms · tracing · runner · evaluators · judge · regression · chaos · monitor · dashboard · live (app ao vivo) · cli
evals/              personas/ (3) · vagas/ (9) · dataset.jsonl (10 casos) · baseline.json
monitoring/         rules.json
tests/test_vigia.py testes do Vigia
.github/workflows/  avaliacao.yml
runs/ reports/      rodadas e painel gerados
```

---

## 10. Equipe e contribuições

| Integrante | Contribuição |
|---|---|
| Bianca Andrade Galvão | _preencher_ |
| Pedro Lima Almeida Santos | _preencher_ |
| Rafael Athaliba Bomfim Fraga | _preencher_ |

### Autoria, código de terceiros e uso de IA

- **Agente avaliado:** [Agente da Meia-Idade](https://github.com/R238Company/meu-emprego-novo), de R238Company, licença MIT. Ficou intacto, exceto pelo provedor `simulated` em `src/llm_factory.py` (seção 1).
- **Escrito pela equipe:** tudo em `vigia/`, `evals/`, `monitoring/`, `tests/test_vigia.py` e `.github/workflows/`, além da persona Carlos. A Dev Procurando e a Ana Souza vêm do repositório original.
- **Bibliotecas:** CrewAI, OpenTelemetry SDK, OpenInference (instrumentação CrewAI) e Arize Phoenix (opcional).
- **IA generativa:** usamos assistentes de IA como apoio na escrita de código, na revisão e na documentação. Todo o conteúdo foi revisado, testado e é de responsabilidade da equipe.

---

## 11. Referências

**Documentação oficial**
- OpenTelemetry. *Semantic Conventions for Generative AI* (spans de modelos e de agentes). https://opentelemetry.io/docs/specs/semconv/gen-ai/
- Arize AI. *OpenInference: semantic conventions e instrumentação para CrewAI*. https://github.com/Arize-ai/openinference
- Arize AI. *Phoenix: documentação e licença*. https://arize.com/docs/phoenix
- CrewAI. *Observability* (AgentOps, Langfuse, Phoenix, OpenLIT e outras). https://docs.crewai.com/observability/overview
- LangChain. *LangSmith: planos e opções de hospedagem*. https://docs.langchain.com/langsmith/platform-setup
- Langfuse. *Self-hosting e licença open source*. https://langfuse.com/self-hosting
- AgentOps. *Integração com CrewAI*. https://docs.crewai.com/observability/agentops
- Ragas. *Documentação e métricas*. https://docs.ragas.io

**Artigos**
- ZHENG, L. et al. *Judging LLM-as-a-Judge with MT-Bench and Chatbot Arena*. NeurIPS 2023. arXiv:2306.05685.
- ES, S. et al. *RAGAS: Automated Evaluation of Retrieval Augmented Generation*. EACL 2024 (demos). arXiv:2309.15217.

**Código-base**
- R238Company. *meu-emprego-novo (Agente da Meia-Idade)*, commit `e51e667`, licença MIT. https://github.com/R238Company/meu-emprego-novo
