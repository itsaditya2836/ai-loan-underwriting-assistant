/* AI Loan Underwriting Assistant: landing page behaviour.
   No dependencies. Every effect has a static fallback and honours reduced motion. */
(() => {
  "use strict";

  const REPO = "https://github.com/itsaditya2836/ai-loan-underwriting-assistant/blob/main/";
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  /* ------------------------------------------------------------ workbench link */
  const config = window.LANDING_CONFIG || {};
  const workbenchUrl = typeof config.workbenchUrl === "string" && /^(?:https?:\/\/|\/(?!\/))/.test(config.workbenchUrl)
    ? config.workbenchUrl
    : "http://localhost:8501";

  // Inside the Streamlit workbench the page is a component (its URL carries
  // ?streamlitUrl=...). Launch then tells Streamlit to open sign-in, using the
  // component message protocol, instead of navigating the frame.
  const inWorkbench = window.parent !== window && new URLSearchParams(location.search).has("streamlitUrl");
  const toStreamlit = (type, extra = {}) => window.parent.postMessage({ isStreamlitMessage: true, apiVersion: 1, type, ...extra }, "*");
  $$("[data-workbench-link]").forEach((a) => {
    a.href = inWorkbench ? "?view=signin" : workbenchUrl;
    if (!inWorkbench) return;
    a.addEventListener("click", (e) => {
      e.preventDefault();
      toStreamlit("streamlit:setComponentValue", { value: "signin", dataType: "json" });
    });
  });
  // Streamlit gives the frame scrolling="no", so the body is the scroller there.
  if (inWorkbench) document.documentElement.classList.add("in-workbench");
  const scroller = inWorkbench ? document.body : window;
  const scrollTop = () => (inWorkbench ? document.body.scrollTop : window.scrollY);
  if (inWorkbench) {
    toStreamlit("streamlit:componentReady");
    toStreamlit("streamlit:setFrameHeight", { height: window.parent.innerHeight || 900 });
  }

  /* ------------------------------------------------------------ in-page links
     Smooth, reduced-motion aware, and independent of the frame's URL. */
  document.addEventListener("click", (e) => {
    const a = e.target.closest('a[href^="#"]');
    if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey) return;
    const target = document.getElementById(a.getAttribute("href").slice(1));
    if (!target) return;
    e.preventDefault();
    target.scrollIntoView({ behavior: reduceMotion.matches ? "auto" : "smooth", block: "start" });
    if (a.closest("#main, .footer")) target.setAttribute("tabindex", "-1"), target.focus({ preventScroll: true });
  });

  /* ------------------------------------------------------------ navigation */
  const nav = $("[data-nav]");
  const toggle = $("[data-nav-toggle]");
  const setSolid = () => nav.classList.toggle("is-solid", scrollTop() > 16);
  setSolid();
  scroller.addEventListener("scroll", setSolid, { passive: true });

  const closeMenu = () => {
    nav.removeAttribute("data-open");
    toggle.setAttribute("aria-expanded", "false");
    $(".sr-only", toggle).textContent = "Open menu";
  };
  toggle.addEventListener("click", () => {
    const open = !nav.hasAttribute("data-open");
    nav.toggleAttribute("data-open", open);
    toggle.setAttribute("aria-expanded", String(open));
    $(".sr-only", toggle).textContent = open ? "Close menu" : "Open menu";
  });
  $$("#nav-menu a").forEach((a) => a.addEventListener("click", closeMenu));
  document.addEventListener("keydown", (e) => { if (e.key === "Escape" && nav.hasAttribute("data-open")) { closeMenu(); toggle.focus(); } });

  const navLinks = $$('.nav__links a[href^="#"]');
  const sectionObserver = new IntersectionObserver((entries) => {
    entries.forEach((entry) => {
      if (!entry.isIntersecting) return;
      navLinks.forEach((a) => {
        const on = a.getAttribute("href") === `#${entry.target.id}`;
        a.classList.toggle("is-active", on);
        if (on) a.setAttribute("aria-current", "true"); else a.removeAttribute("aria-current");
      });
    });
  }, { rootMargin: "-45% 0px -50% 0px" });
  navLinks.forEach((a) => { const s = $(a.getAttribute("href")); if (s) sectionObserver.observe(s); });

  /* ------------------------------------------------------------ reveal on scroll */
  const revealTargets = $$(".reveal, .analysis-grid");
  if ("IntersectionObserver" in window && !reduceMotion.matches) {
    const io = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (entry.isIntersecting) { entry.target.classList.add("is-visible"); io.unobserve(entry.target); }
      });
    }, { rootMargin: "0px 0px -8% 0px", threshold: 0.08 });
    revealTargets.forEach((el, i) => { el.style.transitionDelay = `${(i % 4) * 60}ms`; io.observe(el); });
  } else {
    revealTargets.forEach((el) => el.classList.add("is-visible"));
  }

  /* ------------------------------------------------------------ hero: case moves through the workflow */
  const demo = $("[data-case-demo]");
  if (demo) {
    const status = $("[data-demo-status]", demo);
    const pathSteps = $$(".case-demo__path li", demo);
    const docs = $$("[data-doc]", demo);
    const rows = $$("[data-row]", demo);
    const verdict = $("[data-verdict]", demo);
    let visible = true;
    let runId = 0;

    const setPath = (n) => pathSteps.forEach((li, i) => {
      li.classList.toggle("is-on", i < n);
      li.classList.toggle("is-human", i === 4);
    });
    const showFinal = () => {
      docs.forEach((d) => d.classList.add("is-read"));
      rows.forEach((r) => r.classList.add("is-on"));
      verdict.classList.add("is-on");
      setPath(5);
      demo.classList.add("is-done");
      status.textContent = "Waiting for review";
    };
    const reset = () => {
      docs.forEach((d) => d.classList.remove("is-read", "is-scanning"));
      rows.forEach((r) => r.classList.remove("is-on"));
      verdict.classList.remove("is-on");
      demo.classList.remove("is-done");
      setPath(0);
    };
    const until = async (id) => { while (!visible || document.hidden) { await wait(400); if (id !== runId) return false; } return id === runId; };

    const play = async () => {
      const id = ++runId;
      while (id === runId) {
        reset();
        status.textContent = "Reading documents";
        setPath(1);
        for (const d of docs) {
          if (!(await until(id))) return;
          d.classList.add("is-scanning");
          await wait(620);
          d.classList.remove("is-scanning");
          d.classList.add("is-read");
        }
        status.textContent = "Comparing form and documents";
        setPath(2);
        for (const r of rows.slice(0, 3)) { if (!(await until(id))) return; await wait(520); r.classList.add("is-on"); }
        await wait(500);
        status.textContent = "Scoring risk";
        setPath(3);
        for (const r of rows.slice(3)) { if (!(await until(id))) return; await wait(620); r.classList.add("is-on"); }
        await wait(700);
        status.textContent = "Recommendation ready";
        setPath(4);
        verdict.classList.add("is-on");
        await wait(1100);
        status.textContent = "Waiting for review";
        setPath(5);
        demo.classList.add("is-done");
        await wait(6000);
      }
    };

    if (reduceMotion.matches) {
      showFinal();
    } else {
      new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; }, { threshold: 0.15 }).observe(demo);
      play();
    }
    reduceMotion.addEventListener?.("change", (e) => { if (e.matches) { runId++; showFinal(); } else { play(); } });
  }

  /* ------------------------------------------------------------ architecture explorer */
  const NODES = {
    orchestrator: {
      kind: "Deterministic · workflow coordination", k: "det",
      title: "Central Orchestrator", node: "initialize_case",
      body: "Starts every case. It fixes the case identity, pins the LLM provider route for the run, drives the LangGraph edges and checkpoints, and routes review and resume actions. It never calls a language model.",
      in: "Application ID, submitted profile, operator settings",
      out: "Case identity, route plan, workflow lifecycle",
      guard: "Makes no LLM requests. Provider routes are fixed at start and cannot silently switch mid-run.",
      llm: "None",
      src: "app/orchestration/langgraph_workflow.py",
    },
    classify: {
      kind: "Deterministic · local service", k: "det",
      title: "Document processing and classification", node: "document_intake",
      body: "Copies each committed PDF into a private snapshot and checks it against the SHA-256 recorded at upload. Then classifies it (loan application, identity proof, salary slip, income statement, bank statement) and reads native text with PyMuPDF, or runs Tesseract OCR on scans. PDF producer, dates and re-save layers are kept as forensic indicators.",
      in: "Committed PDFs and their manifest hashes",
      out: "Classified documents, page text, PDF forensics",
      guard: "Missing, changed, symlinked or unknown files are refused before processing.",
      llm: "None",
      src: "app/document_processing/",
    },
    extract: {
      kind: "Deterministic · local service", k: "det",
      title: "Information extraction", node: "document_intake",
      body: "Pulls income, EMI debits, balances, employer and identity fields out of each document. Every value keeps a reference to the document it came from, and duplicates and conflicting values are recorded rather than overwritten.",
      in: "Classified document text",
      out: "Extracted fields with evidence references and conflicts",
      guard: "Sensitive identifiers are masked in conflict telemetry.",
      llm: "None",
      src: "app/document_processing/extractor.py",
    },
    extraction_eval: {
      kind: "Hybrid specialist", k: "hyb",
      title: "Extraction Evaluation Agent", node: "extraction_evaluation",
      body: "Checks what was extracted against the required document set for the employment type. Flags missing categories, ambiguous or low-confidence fields and conflicts, and tags the evidence quality before the three parallel specialists run.",
      in: "Intake evidence, extraction status, conflicts",
      out: "Extraction findings with provenance",
      guard: "Suspect fields and missing evidence stay visible even when advice is unavailable.",
      llm: "Optional summary of quality issues and follow-up",
      src: "app/agents/extraction_eval_agent.py",
    },
    verification: {
      kind: "Hybrid specialist · parallel branch", k: "hyb",
      title: "Data and Document Verification Agent", node: "verification",
      body: "Compares the declared profile with the documentary fields and records each discrepancy, such as income, existing EMI or bank balance. Contradictions take priority over every other evidence state in the final recommendation.",
      in: "Declared profile, documentary fields",
      out: "Discrepancies, verification status, open questions",
      guard: "Agreement between documents is not the same as a human's authorised verification; the two are stored separately.",
      llm: "Optional context for follow-up",
      src: "app/agents/verification_agent.py",
    },
    fraud: {
      kind: "Hybrid specialist · parallel branch", k: "hyb",
      title: "Fraud Investigation Agent", node: "fraud_investigation",
      body: "Runs deterministic anomaly rules: name, income, employer and balance mismatches, undisclosed liabilities, statement arithmetic, implausible profiles and PDF integrity signals. Each indicator has a code and a severity.",
      in: "Applicant and document context, PDF forensics",
      out: "Anomaly flags with code and severity",
      guard: "Advice cannot set severity, and no indicator is treated as proof of fraud.",
      llm: "Optional investigative interpretation",
      src: "app/agents/fraud_agent.py",
    },
    financial: {
      kind: "Hybrid specialist · parallel branch", k: "hyb",
      title: "Financial Analysis Agent", node: "financial_analysis",
      body: "Computes the amortised EMI for the requested loan at the benchmark rate, existing-obligation DTI, post-loan FOIR and cash flow, and repeats the ratios on documented income as a stress test.",
      in: "Declared income and liabilities, loan terms, income evidence",
      out: "Typed financial state and stressed scenarios",
      guard: "Advice cannot change any calculated value. Missing or conflicting inputs stay explicit.",
      llm: "Optional summary of documented concerns",
      src: "app/agents/financial_agent.py",
    },
    join: {
      kind: "Graph join", k: "det",
      title: "Specialist join", node: "specialist_join",
      body: "LangGraph waits here until Verification, Fraud Investigation and Financial Analysis have all written their sections of the case state. Only then does risk scoring start.",
      in: "Three parallel branch results",
      out: "Merged case state",
      guard: "Risk is never scored on a partial picture.",
      llm: "None",
      src: "app/orchestration/langgraph_workflow.py",
    },
    risk: {
      kind: "Hybrid specialist · machine learning", k: "hyb",
      title: "Credit Risk Assessment Agent", node: "credit_risk",
      body: "Builds the 15-feature vector defined by a versioned feature contract and scores it with a local scikit-learn Random Forest, on declared figures and again on documented ones. Returns LOW, MEDIUM or HIGH with a score.",
      in: "Typed applicant and financial features",
      out: "Risk class, score, features used",
      guard: "The model loads only if its SHA-256 matches the reviewed file. Advice cannot overwrite the score.",
      llm: "Optional plain-language factor summary",
      src: "app/agents/risk_agent.py",
    },
    decision: {
      kind: "Hybrid specialist", k: "hyb",
      title: "Underwriting and Final Assessment Agent", node: "underwriting_decision",
      body: "Applies 12 eligibility rules and a fixed precedence (contradictions, then unavailable, missing and unverified evidence) to recommend APPROVE, REJECT or MANUAL_REVIEW with reason codes, blocking factors and review requirements. Can add an AI case summary.",
      in: "All specialist sections, eligibility policy",
      out: "Recommendation, reason codes, review requirements",
      guard: "Cannot authorise loan execution. The summary is withheld if it is not grounded in known evidence.",
      llm: "Optional AI case summary",
      src: "app/agents/decision_agent.py",
    },
    review: {
      kind: "Human", k: "human",
      title: "Human review", node: "human_review_interrupt",
      body: "The graph pauses with a LangGraph interrupt. An underwriter or supervisor can start review, approve, reject, request additional information, return the case for investigation or return it to pending. Each action is attributed and appended to the review history.",
      in: "Recommendation and full case state",
      out: "Review status and human decision",
      guard: "Maker-Checker: the person who submitted a case cannot review it.",
      llm: "None",
      src: "app/api/routes/workflows.py",
    },
    supplementary: {
      kind: "Deterministic · review route", k: "det",
      title: "Supplementary intake", node: "supplementary_intake",
      body: "When a reviewer asks for more evidence, new PDFs are uploaded under new names, verified and processed, and the case returns to Extraction Evaluation. Earlier disagreements are kept, not erased.",
      in: "New committed documents",
      out: "Updated evidence, back to extraction_evaluation",
      guard: "Authorised conflict reconciliation records actor, reason, field and document hashes.",
      llm: "None",
      src: "app/orchestration/langgraph_intake.py",
    },
    post_review: {
      kind: "Deterministic · review route", k: "det",
      title: "Post-review verification", node: "post_review_verification",
      body: "On approval the workflow re-checks verification on the current evidence and runs the decision step again before finalising.",
      in: "Approval action, current evidence",
      out: "Refreshed verification and decision",
      guard: "An approval cannot finalise against stale evidence.",
      llm: "None",
      src: "app/orchestration/langgraph_review.py",
    },
    finalize: {
      kind: "Deterministic", k: "det",
      title: "Finalize workflow", node: "finalize_workflow",
      body: "Closes the run, writes the final state snapshot and execution records, and ends the graph.",
      in: "Final case state",
      out: "Stored run and snapshot",
      guard: "Recommendation, workflow status, review status and human decision stay four separate values.",
      llm: "None",
      src: "app/orchestration/langgraph_workflow.py",
    },
    state: {
      kind: "Shared state", k: "det",
      title: "Typed case state", node: "UnderwritingGraphState",
      body: "One Pydantic-typed state object is the only channel between agents. Each specialist reads what it needs and writes its own section; LangGraph merges the parallel writes.",
      in: "Every node",
      out: "Every node",
      guard: "Agents never message each other directly, so every hand-off is inspectable.",
      llm: "None",
      src: "app/schemas/case_state.py",
    },
    provider: {
      kind: "LLM integration · optional", k: "llm",
      title: "ProviderManager", node: "Groq · Gemini",
      body: "The single gateway for LLM calls from the six hybrid specialists. Supports Groq (openai/gpt-oss-20b) and Gemini (gemini-3.1-flash-lite) with configurable fallback. Each call reserves budget first, requests structured output and is validated against a Pydantic schema.",
      in: "Typed, bounded advisory requests",
      out: "Validated advice, or an unavailable state",
      guard: "Disabled unless enabled in settings. Per-case call and cost limits. Invalid output degrades to no advice.",
      llm: "Groq and Gemini adapters",
      src: "app/llm/provider_manager.py",
    },
    store: {
      kind: "Persistence", k: "det",
      title: "SQLite stores", node: "application DB + checkpoint DB",
      body: "The application database holds submissions, document manifests, runs, review events, agent audit rows and the LLM budget ledger, migrated with Alembic. A separate SQLite file holds LangGraph checkpoints for resuming paused cases.",
      in: "Workflow writes",
      out: "Audit history, resumable checkpoints",
      guard: "Review, agent and document event tables are append-only.",
      llm: "None",
      src: "app/database/workflow_store.py",
    },
  };

  const graph = $("[data-graph]");
  const inspector = $("[data-inspector]");
  if (graph && inspector) {
    const svg = $("[data-graph-edges]", graph);
    const nodeEl = (key) => key === "intake" ? $("#g-intake") : $(`[data-node="${key}"]`, graph);
    const EDGES = [
      ["orchestrator", "intake", "flow"],
      ["intake", "extraction_eval", "flow"],
      ["extraction_eval", "verification", "flow"],
      ["extraction_eval", "fraud", "flow"],
      ["extraction_eval", "financial", "flow"],
      ["verification", "join", "flow"],
      ["fraud", "join", "flow"],
      ["financial", "join", "flow"],
      ["join", "risk", "flow"],
      ["risk", "decision", "flow"],
      ["decision", "review", "flow"],
      ["review", "supplementary", "down"],
      ["review", "post_review", "down"],
      ["review", "finalize", "down"],
      ["supplementary", "extraction_eval", "loop-left"],
      ["post_review", "decision", "loop-right"],
      ...["extraction_eval", "verification", "fraud", "financial", "risk", "decision"].map((k) => ["provider", k, "llm"]),
    ];
    const NS = "http://www.w3.org/2000/svg";
    let selected = "orchestrator";

    const box = (el, origin) => {
      const r = el.getBoundingClientRect();
      return { l: r.left - origin.left, r: r.right - origin.left, t: r.top - origin.top, b: r.bottom - origin.top, cx: (r.left + r.right) / 2 - origin.left, cy: (r.top + r.bottom) / 2 - origin.top };
    };

    const draw = () => {
      const origin = graph.getBoundingClientRect();
      svg.setAttribute("viewBox", `0 0 ${origin.width} ${origin.height}`);
      svg.replaceChildren();
      const stacked = window.matchMedia("(max-width: 900px)").matches;
      const mainCol = box($(".g-row", graph), origin);
      EDGES.forEach(([from, to, type]) => {
        const a = nodeEl(from), b = nodeEl(to);
        if (!a || !b) return;
        const A = box(a, origin), B = box(b, origin);
        let d;
        if (type === "flow" || type === "down") {
          const my = (A.b + B.t) / 2;
          d = `M${A.cx},${A.b} C${A.cx},${my} ${B.cx},${my} ${B.cx},${B.t}`;
        } else if (type === "loop-left") {
          const x = Math.max(6, mainCol.l - (stacked ? 8 : 18));
          d = `M${A.l},${A.cy} H${x} V${B.cy} H${B.l}`;
        } else if (type === "loop-right") {
          const x = mainCol.r + (stacked ? 8 : 18);
          d = `M${A.r},${A.cy} H${x} V${B.cy} H${B.r}`;
        } else { // llm
          if (stacked) { d = `M${A.cx},${A.t} C${A.cx},${A.t - 120} ${B.r + 40},${B.cy} ${B.r},${B.cy}`; }
          else { const mx = (A.l + B.r) / 2; d = `M${A.l},${A.cy} C${mx},${A.cy} ${mx},${B.cy} ${B.r},${B.cy}`; }
        }
        const p = document.createElementNS(NS, "path");
        p.setAttribute("d", d);
        p.dataset.from = from; p.dataset.to = to;
        p.setAttribute("class", type === "llm" ? "e-llm" : type.startsWith("loop") ? "e-loop" : "e-flow");
        svg.appendChild(p);
      });
      // labels for the two review loops
      const label = (text, x, y) => {
        const t = document.createElementNS(NS, "text");
        t.setAttribute("x", x); t.setAttribute("y", y); t.setAttribute("class", "e-label");
        t.textContent = text; svg.appendChild(t);
      };
      if (!stacked) {
        const ev = box(nodeEl("extraction_eval"), origin);
        label("↺ more evidence", Math.max(4, mainCol.l - 14), ev.cy - 8);
      }
      highlight();
    };

    const highlight = () => {
      $$("path", svg).forEach((p) => {
        const hit = p.dataset.from === selected || p.dataset.to === selected
          || (selected === "classify" || selected === "extract") && (p.dataset.from === "intake" || p.dataset.to === "intake");
        p.classList.toggle("is-hot", hit);
      });
    };

    const fill = (key) => {
      const n = NODES[key];
      if (!n) return;
      selected = key;
      $$("[data-node]", graph).forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.node === key)));
      const set = (k, v) => { $(`[data-i="${k}"]`, inspector).textContent = v; };
      set("kind", n.kind); set("title", n.title); set("node", n.node); set("body", n.body);
      set("in", n.in); set("out", n.out); set("guard", n.guard); set("llm", n.llm);
      $('[data-i="kind"]', inspector).dataset.kind = n.k;
      const src = $('[data-i="src"]', inspector);
      src.href = REPO + n.src; src.textContent = `${n.src} ↗`;
      inspector.classList.remove("is-swap"); void inspector.offsetWidth; inspector.classList.add("is-swap");
      highlight();
    };

    $$("[data-node]", graph).forEach((b) => {
      b.setAttribute("aria-pressed", "false");
      b.addEventListener("click", () => { fill(b.dataset.node); placeInspector(b); });
    });
    $("[data-llm-toggle]").addEventListener("change", (e) => graph.classList.toggle("show-llm", e.target.checked));

    // On narrow screens the inspector opens right under the tapped node;
    // on wide screens it lives in its own column next to the graph.
    const home = inspector.parentElement;
    const narrow = window.matchMedia("(max-width: 900px)");
    const placeInspector = (button) => {
      if (!narrow.matches) { if (inspector.parentElement !== home) home.appendChild(inspector); return; }
      const anchor = button.closest(".g-row, .g-side"); // below the whole row, so rows stay intact
      anchor.after(inspector);
      inspector.scrollIntoView({ block: "start", behavior: reduceMotion.matches ? "auto" : "smooth" });
    };
    narrow.addEventListener?.("change", () => { if (!narrow.matches && inspector.parentElement !== home) home.appendChild(inspector); });
    if (narrow.matches) $(".g-row", graph).after(inspector);

    fill("orchestrator");
    draw();
    let raf = 0;
    const redraw = () => { cancelAnimationFrame(raf); raf = requestAnimationFrame(draw); };
    new ResizeObserver(redraw).observe(graph);
    document.fonts?.ready.then(redraw);
  }

  /* ------------------------------------------------------------ how it works: scroll-driven stage card */
  const steps = $$("[data-step-i]");
  const card = $("[data-stage-card]");
  if (steps.length && card) {
    steps.forEach((s) => {
      const pre = document.createElement("pre");
      pre.className = "step__state mono";
      pre.setAttribute("aria-hidden", "true");
      pre.textContent = s.dataset.state;
      s.appendChild(pre);
    });
    const bars = $$(".stage-card__path i", card);
    const humanSteps = new Set([6]);
    let current = -1;
    const setStep = (i) => {
      if (i === current) return;
      current = i;
      const s = steps[i];
      steps.forEach((el, j) => el.classList.toggle("is-active", j === i));
      bars.forEach((b, j) => b.classList.toggle("is-on", j <= i));
      $("[data-stage-n]", card).textContent = `${String(i + 1).padStart(2, "0")} / ${String(steps.length).padStart(2, "0")}`;
      $("[data-stage-title]", card).textContent = s.dataset.title;
      $("[data-stage-who]", card).textContent = s.dataset.who;
      $("[data-stage-state]", card).textContent = s.dataset.state;
      card.dataset.whoKind = humanSteps.has(i) ? "human" : "";
      card.classList.remove("is-swap"); void card.offsetWidth; card.classList.add("is-swap");
    };
    setStep(0);
    const io = new IntersectionObserver((entries) => {
      entries.forEach((e) => { if (e.isIntersecting) setStep(Number(e.target.dataset.stepI)); });
    }, { rootMargin: "-42% 0px -52% 0px" });
    steps.forEach((s) => io.observe(s));
  }

  /* ------------------------------------------------------------ application showcase */
  const SHOTS = {
    overview: { file: "overview", url: "Overview", caption: "Dashboard: the work queue, cases that need attention and recent decisions for the signed-in role.", alt: "Workbench dashboard with case counts and a list of cases that need attention" },
    intake: { file: "intake", url: "New application", caption: "Applicant intake: a four-step form for the loan officer: applicant details, financials, supporting PDFs, then review and submit.", alt: "New application form at step 1 of 4, applicant details" },
    case: { file: "case", url: "Case · Summary", caption: "Case summary: recommendation, risk gauge, policy and FOIR tiles, and form versus document figures in one view.", alt: "Case summary page with recommendation, risk gauge and comparison tiles" },
    documents: { file: "documents", url: "Case · Documents", caption: "Documents: every uploaded file with its origin, detected type, processing status and the run that used it, plus the required-document checklist.", alt: "Documents tab listing four classified PDFs and the package status" },
    analysis: { file: "analysis", url: "Case · Analysis", caption: "Analysis: eligibility, risk, fraud and verification results side by side, then the recorded findings grouped by why human review is needed.", alt: "Analysis tab with evaluation details and grouped findings" },
    review: { file: "review", url: "Review queue", caption: "Review queue: cases waiting for a human decision, most urgent first, with the AI recommendation, risk and the triggers behind it.", alt: "Underwriter review queue listing three pending cases" },
    audit: { file: "audit", url: "Case · Workflow and audit", caption: "Workflow and audit: the LangGraph thread and stage, the human review status, and each specialist's non-authoritative LLM advisory.", alt: "Workflow and audit panel with thread status and specialist advisories" },
  };
  const tabs = $$("[data-shot]");
  const img = $("[data-shot-img]");
  if (tabs.length && img) {
    const urlEl = $("[data-shot-url]");
    const capEl = $("[data-shot-caption]");
    const panel = $("#shot-panel");
    img.addEventListener("load", () => img.classList.remove("is-loading"));
    img.addEventListener("error", () => {
      img.classList.remove("is-loading");
      img.removeAttribute("src");
      capEl.textContent = `Screenshot not added yet: save a 1440 × 900 capture as landing/assets/screens/${img.dataset.pending}.webp.`;
    });
    const select = (tab, focus = false) => {
      const s = SHOTS[tab.dataset.shot];
      tabs.forEach((t) => { const on = t === tab; t.setAttribute("aria-selected", String(on)); t.tabIndex = on ? 0 : -1; });
      panel.setAttribute("aria-labelledby", tab.id);
      img.classList.add("is-loading");
      img.dataset.pending = s.file;
      img.src = `assets/screens/${s.file}.webp`;
      img.alt = s.alt;
      urlEl.textContent = `localhost · ${s.url}`;
      capEl.textContent = s.caption;
      if (focus) tab.focus();
    };
    tabs.forEach((t, i) => {
      t.addEventListener("click", () => select(t));
      t.addEventListener("keydown", (e) => {
        const dir = { ArrowRight: 1, ArrowLeft: -1 }[e.key];
        if (dir) { e.preventDefault(); select(tabs[(i + dir + tabs.length) % tabs.length], true); }
        if (e.key === "Home") { e.preventDefault(); select(tabs[0], true); }
        if (e.key === "End") { e.preventDefault(); select(tabs[tabs.length - 1], true); }
      });
    });
    select(tabs[0]);
    // warm the cache for the other screens once the page is idle
    (window.requestIdleCallback || setTimeout)(() => Object.values(SHOTS).slice(1).forEach((s) => { const i = new Image(); i.src = `assets/screens/${s.file}.webp`; }));
  }
})();
