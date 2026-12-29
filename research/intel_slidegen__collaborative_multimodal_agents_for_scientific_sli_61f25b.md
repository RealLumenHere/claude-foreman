# SlideGen: what a six-agent paper-to-slides pipeline means for self-hosted AI

*Research brief, wq#5514, 2026-12-28. Subject: Liang et al., "SlideGen: Collaborative Multimodal Agents for Scientific Slide Generation", ACM MM '26, doi:10.1145/3767308.3835435 (arXiv:2512.04529) [1].*

**Evidence level.** This is a reading of the paper (arXiv v2 and v3), the project page, and the repository README and metadata, all checked on 2026-12-28. SlideGen itself was not run. Result figures are the authors' own. Two code sketches near the end were executed with stub node bodies (LangGraph 1.3.6, python-pptx 1.0.2); everything else in section 3 is design, not a tested deployment.

## Bottom line

- SlideGen converts a paper PDF into an editable PPTX using six narrow agents and a fixed library of 19 layouts. Most of the "design" lives in templates and deterministic code; the models make small, structured decisions.
- Output quality tracks the backbone model. On GPT-4o it beats every baseline the authors tested. On a 7B open vision-language model (VLM) its comprehension score falls by roughly 30% and its layout score drops from 81 to 50.
- For a homelab, the realistic options are a hybrid (strong model for the outline, local models for the rest) or a re-implementation that moves work into code. A fully local 8B-class pipeline is an experiment, not a finished tool.

## 1. What it is and why it matters

Turning a paper into a talk is a planning problem as much as a summarization one: decide the story, pick the figures and equations that carry it, and lay out each page so it is neither crowded nor empty. SlideGen, from Stony Brook, NYU, UBC, UCLA and Fudan, splits that job across specialized VLM agents and writes a normal PPTX that opens in PowerPoint or Keynote [1][3]. It appeared on arXiv in December 2025 and was published in the ACM Multimedia 2026 proceedings (Rio de Janeiro, November 2026) [1].

Why a self-hoster should care:

1. **It is a clean reference design for document-to-artifact agents.** Each agent emits JSON against a schema and code assembles the file, so every step can be validated and retried. That pattern is what survives weaker models.
2. **The paper tests open models and reports the gap.** Qwen2.5-VL at 7B and 72B is benchmarked alongside GPT-4o and GPT-5 [1].
3. **One of its metrics needs no model at all.** The layout-density score is computed from slide geometry, so you can gate decks on it for free.
4. **The code is MIT-licensed**, but the README documents only an OpenAI key path [3]. Expect to do integration work.

## 2. Technical findings

### Pipeline

Preprocessing converts the PDF to Markdown with Docling and Marker, following Paper2Poster [6], and builds two asset stores: headings mapped to paragraphs, and figure or table captions mapped to image files [1][2]. Six agents then run across four stages:

| Agent | Job | Output |
|---|---|---|
| Outliner | Reads the whole paper, plans sections and slides | Two-level JSON outline with a title and short summary per slide |
| Mapper | Assigns figures and tables to the slides they support | Slide index plus a rationale; irrelevant assets stay unassigned |
| Formulizer | Grounds equations to sections | LaTeX or an image crop, plus a short explanation |
| Arranger | Picks one of 19 templates by element count, type, image size and aspect ratio | A nearly complete deck |
| Refiner | Merges sparse text-only slides, handles overflow, sets a theme color | Final deck |
| Speaker | Writes short presenter notes, reusing the Mapper and Formulizer rationales | Speaker notes |

The template library covers text-only, image left/right/top, two to four images, and formula variants (for example `T2_ImageRight`, `T10_4Img_2x2Grid`, `T14_ImageRight_1Formula`, `T19_TextMerge`), each with a selection rule [1]. Theme color is deterministic HSV math on colors extracted from the paper's figures, with a fixed blue fallback; the model only proposes small adjustments [1].

One caution on the "visual-in-the-loop" label: in the text I could extract, the visual signal is asset geometry and figure color. I did not find a render, critique and repair loop like PosterAgent's Painter and Commenter [6]. Read the code before assuming one exists.

### Evaluation

The benchmark is 200 oral papers: 100 from ICLR, 70 from ICML, 30 from NeurIPS, 2022 to 2025 [1]. Four measurements:

- **SlideQA.** 100 multiple-choice questions per paper (50 verbatim, 50 interpretive) answered by six reader models that see only the rendered slides and speaker notes. This adapts PaperQuiz from Paper2Poster [1][6].
- **Perplexity** of the slide text under Llama-2-7B, as a fluency proxy.
- **Geometry-Aware Density (GAD).** Per slide, a weighted sum of an occupancy term, `1 - |ρ - τ|` for filled fraction ρ against a target τ, and a fragmentation term that peaks at four elements. Fitted against 40 human raters on about 750 pages, it reaches Spearman 0.82 [1].
- **VLM-as-judge.** GPT-4o scores Content, Design and Coherence from 1 to 5, the PPTEval rubric from PPTAgent [1][4].

### Results

| System, backbone | SlideQA ↑ | Perplexity ↓ | Density ↑ | Judge ↑ |
|---|---|---|---|---|
| Single-shot HTML, GPT-4o | 78.70 | 200.79 | 43.24 | 3.25 |
| PPTAgent, GPT-4o | 56.07 | 721.54 | 54.49 | 3.26 |
| PosterAgent, GPT-4o | 72.12 | 139.67 | 71.76 | 3.73 |
| **SlideGen, GPT-4o** | **83.90** | **50.59** | **80.99** | **4.32** |
| PosterAgent, Qwen2.5-VL-72B | 62.37 | 150.60 | 52.58 | 3.12 |
| SlideGen, Qwen2.5-VL-72B | 67.50 | 80.90 | 55.61 | 3.32 |
| PosterAgent, Qwen2.5-VL-7B | 51.93 | 450.30 | 45.13 | 2.65 |
| SlideGen, Qwen2.5-VL-7B | 58.15 | 180.50 | 49.57 | 2.92 |

Source: main results table in [1], as extracted from the arXiv v3 HTML.

What I take from it:

- **The pipeline helps at every model size, but it does not close the model gap.** SlideGen beats PosterAgent on the same backbone in all three tiers, yet SlideGen on the 72B open model still trails plain HTML generation from GPT-4o on SlideQA (67.50 against 78.70).
- **A single HTML prompt already communicates well.** With GPT-5 the HTML baseline scores 79.31 on SlideQA against SlideGen's 80.19 [1]. What the agents buy is layout and fluency: on GPT-4o, density 81 against 43 and judge 4.32 against 3.25. If you only need the content across, a one-shot HTML or Markdown deck is a fair baseline to beat.
- **Newer is not automatically better.** The GPT-4o variant outscored the GPT-5 variant on SlideQA, density and judge score (GPT-5 was marginally better on perplexity), and the authors report GPT-5 as more sensitive to prompt wording [1].
- **The Outliner matters most.** Removing it costs about 14 points of interpretive accuracy and pushes perplexity from 51 to 119; removing the Mapper costs 8.4 interpretive points; removing the Arranger hurts density most [1]. The authors also note that Outliner and Arranger account for most of the token cost.
- **Human check.** In a 30-person study, 28 chose SlideGen on the preference question [1].

Stated limits: dependence on a strong backbone, and a fixed template set that needs manual work for new layout types. The authors list human-in-the-loop iteration and learned layout selection as future work [1].

### Where it sits in the field

- **PPTAgent** (EMNLP 2025) edits reference decks in two stages and introduced PPTEval [4].
- **AutoPresent** (CVPR 2025) showed that generating slide code beats generating slide images, using a fine-tuned 8B Llama model, but targets single slides [5].
- **Paper2Poster** (NeurIPS 2025) is the closest relative: SlideGen reuses its parsing approach and quiz metric and benchmarks against its PosterAgent. Its authors report open-model variants beating GPT-4o multi-agent systems with 87% fewer tokens [6].
- **DECKBench** (KDD '26) adds multi-turn editing evaluation [7]. **SlideLab** adds a grounding-verification agent and an audience-simulation evaluator that catches falsified numbers [8]. SlideGen has no equivalent grounding step among its six agents.

## 3. Applying it with Ollama, LangGraph, n8n and Docker

### Option A: run upstream

Condensed from the README [3]:

```bash
conda create -n paper2pptx python=3.12 -y && conda activate paper2pptx
python -m pip install --no-build-isolation \
  "python-pptx @ https://codeload.github.com/Force1ess/python-pptx/zip/dc356685d4d210a10abe1ffab3c21315cdfae63d"
pip install -r requirements.txt
export OPENAI_API_KEY=...   # the only backend the README documents
python -m SlidesAgent.new_pipeline_logtime --paper_path=/path/paper.pdf \
  --model_name_t="4o" --model_name_v="4o"
```

The README also has you install LibreOffice for headless rendering and format conversion. Output lands under `contents/<paper_name>/`, and there is a web UI (uvicorn backend on port 8000, npm frontend). At 19 stars, 3 open issues and a last push on 2026-06-01, treat it as research code. The separate text and vision model flags suggest per-role routing, but the README does not say whether an OpenAI-compatible base URL (Ollama, LiteLLM) is accepted. Check the source first.

### Option B: local models through Ollama

What the documentation supports:

- Ollama accepts a JSON schema in the `format` field and constrains output to it, including for vision models [9]. That is the right primitive for every SlideGen agent: pass a Pydantic `model_json_schema()` and validate the reply with `model_validate_json`.
- The OpenAI-compatible endpoint at `http://localhost:11434/v1/` supports vision, with base64 images only [10].
- Sizes: `qwen2.5vl:7b` is 6.0 GB and `qwen2.5vl:72b` is 49 GB; `qwen3-vl:8b` is 6.1 GB and `qwen3-vl:32b` is 21 GB [11].

What the paper implies: the 7B tier yields a deck the judge scores 2.92 of 5. Qwen3-VL and newer open models were not tested, so whether they close the gap is something you would have to measure.

### Option C: rebuild the pattern in LangGraph

SlideGen's stages map directly to graph nodes. LangGraph adds a pause for human approval, which the paper lists as future work, plus resumable state. `interrupt()` suspends the graph and a checkpointer saves state until you resume it [12]. The skeleton below ran with stub nodes: it paused after the outline, took an edited outline on resume, and looped the Arranger once when the density gate failed.

```python
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

def approve(s):
    edited = interrupt({"outline": s["outline"]})   # human edits or accepts
    return {"outline": edited or s["outline"]}

def gate(s):
    return "arrange" if s["gad"] < 0.6 and s["tries"] < 2 else "speak"

g = StateGraph(Deck)   # Deck: a TypedDict holding outline, plan, pptx, gad, tries
for name, fn in [("parse", parse), ("outline", outline), ("approve", approve),
                 ("map", map_assets), ("arrange", arrange), ("render", render), ("speak", speak)]:
    g.add_node(name, fn)
for a, b in [(START, "parse"), ("parse", "outline"), ("outline", "approve"),
             ("approve", "map"), ("map", "arrange"), ("arrange", "render"), ("speak", END)]:
    g.add_edge(a, b)
g.add_conditional_edges("render", gate, ["arrange", "speak"])
graph = g.compile(checkpointer=InMemorySaver())   # durable checkpointer in production
```

Resume a paused run with `graph.invoke(Command(resume=edited_outline), config)` on the same `thread_id`.

The gate is a geometry-only density check. This version also ran, and ranked a balanced test deck (0.77) above a cluttered one (0.48):

```python
from pptx import Presentation

def gad(path, tau=0.55, m_star=4, kappa=6.3, lam=0.6):
    prs = Presentation(path)
    area = prs.slide_width * prs.slide_height
    scores = []
    for slide in prs.slides:
        shapes = [s for s in slide.shapes if s.width and s.height]
        rho = min(1.0, sum(s.width * s.height for s in shapes) / area)
        om = 1 - abs(rho - tau)
        fr = max(0.0, 1 - (len(shapes) - m_star) ** 2 / kappa)
        scores.append(lam * om + (1 - lam) * fr)
    return sum(scores) / len(scores)
```

`m_star`, `kappa` and the 0.6 weight are the paper's fitted values [1]. `tau=0.55` and the 0.6 gate threshold are my placeholders: I could not extract the paper's target occupancy, and the paper uses an effective element count where this uses a raw shape count. Calibrate both on decks you consider good.

Design choices that follow from the paper's own numbers:

- Put your strongest model on the Outliner, the agent whose removal hurts most.
- Make template selection a rule table first. The paper publishes a rule per template, so a model is only needed for ties.
- Keep color, merging and overflow handling in code, as upstream does.

### n8n and Docker

Use n8n as the trigger and delivery layer: a webhook receives a PDF, an HTTP Request node posts it to your generator service, and a final node sends the PPTX path. Since n8n 2.0 the Execute Command and Local File Trigger nodes are disabled by default for security and must be re-enabled through `NODES_EXCLUDE` [13]. Calling a service over HTTP avoids needing either.

A minimal stack is four containers: Ollama; Docling's server (`quay.io/docling-project/docling-serve`, port 5001) for parsing [14]; your generator (Python, python-pptx, LibreOffice for headless rendering); and n8n. Mount papers read-only, give the generator no Docker socket, and treat paper text as untrusted input, since it flows straight into prompts.

## 4. Next steps

1. **Establish a baseline.** Run upstream on three papers you know well with the documented command. Record wall time, token counts and failures. Also generate a one-shot HTML deck from the same model as a control.
2. **Stand up the density gate.** Run the `gad` function over decks you made by hand to set `tau` and the threshold. It needs no GPU.
3. **Swap agents to local models one at a time.** Start with Speaker and Mapper, keep the Outliner on your strongest model, and compare with a 20-question quiz per paper answered from the slides alone.
4. **Add the outline approval pause** before any layout work. It is the cheapest point for a human to correct the story.
5. **Add a grounding check upstream lacks.** Every number on a slide should appear in the source Markdown; a regular-expression pass catches most fabrications.
6. **Set a stop rule.** If a local deck needs more manual repair than building from the outline by hand, stay hybrid and revisit when a new open VLM ships.

## What this brief does not establish

- No run of SlideGen, so no first-hand timing, cost or failure data.
- Values inside the paper's figures (cost, some ablation rows, prompts) were not readable, and whether upstream accepts OpenAI-compatible local endpoints is unverified.

## Sources

1. Liang, Zhang, Zhang, Su, Xu, Sun, You. "SlideGen: Collaborative Multimodal Agents for Scientific Slide Generation." Proc. 34th ACM International Conference on Multimedia (MM '26). https://doi.org/10.1145/3767308.3835435 ; preprint v3, 2026-08-22: https://arxiv.org/abs/2512.04529
2. SlideGen project page. https://y-research-sbu.github.io/SlideGen
3. SlideGen repository (MIT). README and repository metadata read 2026-12-28. https://github.com/Y-Research-SBU/SlideGen
4. Zheng et al. "PPTAgent: Generating and Evaluating Presentations Beyond Text-to-Slides." EMNLP 2025. https://aclanthology.org/2025.emnlp-main.728
5. Ge et al. "AutoPresent: Designing Structured Visuals from Scratch." CVPR 2025. https://arxiv.org/abs/2501.00912
6. Pang et al. "Paper2Poster: Towards Multimodal Poster Automation from Scientific Papers." NeurIPS 2025 Datasets and Benchmarks. https://arxiv.org/abs/2505.21497
7. Jang et al. "DECKBench" (Deck Edits & Compliance Kit Benchmark). KDD '26. https://arxiv.org/abs/2602.13318
8. Vats et al. "SlideLab: Audience-Centered Scientific Slide Generation and Evaluation." https://arxiv.org/pdf/2609.30294
9. Ollama documentation, Structured Outputs. https://docs.ollama.com/capabilities/structured-outputs
10. Ollama documentation, OpenAI compatibility. https://docs.ollama.com/api/openai-compatibility
11. Ollama library: https://ollama.com/library/qwen2.5vl and https://ollama.com/library/qwen3-vl
12. LangGraph documentation, Interrupts and Persistence. https://docs.langchain.com/oss/python/langgraph/interrupts ; https://docs.langchain.com/oss/python/persistence
13. n8n 2.0 breaking change (Execute Command and Local File Trigger disabled by default), as quoted in https://community.n8n.io/t/execute-command-node-has-removed/233388 and https://github.com/n8n-io/n8n/issues/23439
14. Docling. https://github.com/docling-project/docling ; server container as shown in https://docling-project.github.io/docling-graph/fundamentals/pipeline-configuration/docling-serve/
