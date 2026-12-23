import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";

async function api(path, options = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json", ...(options.headers || {}) },
    ...options,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

function renderInline(text) {
  const parts = text.split(/(`[^`]+`|\*\*[^*]+\*\*)/g);
  return parts.map((part, idx) => {
    if (part.startsWith("`") && part.endsWith("`")) return <code key={idx}>{part.slice(1, -1)}</code>;
    if (part.startsWith("**") && part.endsWith("**")) return <strong key={idx}>{part.slice(2, -2)}</strong>;
    return part;
  });
}

function MarkdownView({ text }) {
  const blocks = useMemo(() => {
    const lines = (text || "").replace(/\r\n/g, "\n").split("\n");
    const out = [];
    let i = 0;
    while (i < lines.length) {
      const line = lines[i];
      if (!line.trim() || line.trim().startsWith("<!--")) {
        if (line.trim().startsWith("<!--")) {
          while (i < lines.length && !lines[i].includes("-->")) i++;
        }
        i++;
        continue;
      }
      if (line.startsWith("# ")) {
        out.push(<h1 key={i}>{renderInline(line.slice(2))}</h1>);
        i++;
      } else if (line.startsWith("## ")) {
        out.push(<h2 key={i}>{renderInline(line.slice(3))}</h2>);
        i++;
      } else if (line.startsWith("### ")) {
        out.push(<h3 key={i}>{renderInline(line.slice(4))}</h3>);
        i++;
      } else if (line.startsWith("- ") || line.startsWith("* ")) {
        const items = [];
        const start = i;
        while (i < lines.length && (lines[i].startsWith("- ") || lines[i].startsWith("* "))) {
          items.push(<li key={i}>{renderInline(lines[i].slice(2))}</li>);
          i++;
        }
        out.push(<ul key={start}>{items}</ul>);
      } else if (/^\d+\.\s/.test(line)) {
        const items = [];
        const start = i;
        while (i < lines.length && /^\d+\.\s/.test(lines[i])) {
          items.push(<li key={i}>{renderInline(lines[i].replace(/^\d+\.\s/, ""))}</li>);
          i++;
        }
        out.push(<ol key={start}>{items}</ol>);
      } else {
        const para = [];
        const start = i;
        while (
          i < lines.length &&
          lines[i].trim() &&
          !lines[i].startsWith("#") &&
          !lines[i].startsWith("- ") &&
          !lines[i].startsWith("* ") &&
          !/^\d+\.\s/.test(lines[i])
        ) {
          para.push(lines[i]);
          i++;
        }
        out.push(<p key={start}>{renderInline(para.join(" "))}</p>);
      }
    }
    return out;
  }, [text]);
  return <div className="md-view">{blocks}</div>;
}

function DiffBlock({ text }) {
  const lines = (text || "").split("\n");
  return (
    <div className="diff-view">
      {lines.map((line, i) => {
        let cls = "diff-line";
        if (line.startsWith("+") && !line.startsWith("+++")) cls += " add";
        else if (line.startsWith("-") && !line.startsWith("---")) cls += " del";
        else if (line.startsWith("@@") || line.startsWith("diff --git")) cls += " hunk";
        return (
          <div key={i} className={cls}>
            {line || " "}
          </div>
        );
      })}
    </div>
  );
}

function plainDefectStatus(status) {
  if (status === "VERIFIED_DEFECT") return { label: "Bug Confirmed by Test", cls: "badge-green" };
  if (status === "[UNVERIFIED]") return { label: "Unverified Suspicion", cls: "badge-amber" };
  if (status === "FALSE_POSITIVE") return { label: "Not a Bug (Test Passed)", cls: "badge-purple" };
  if (status === "INCONCLUSIVE") return { label: "Inconclusive Test", cls: "badge-gray" };
  return { label: status || "Unknown", cls: "badge-gray" };
}

function workspaceStatusInfo(ws) {
  if (ws.findings_total > 0) {
    const parts = [];
    if (ws.findings_verified > 0) {
      parts.push(`${ws.findings_verified} Confirmed`);
    }
    if (ws.findings_inconclusive > 0) {
      parts.push(`${ws.findings_inconclusive} Inconclusive`);
    }
    if (ws.findings_unverified > 0) {
      parts.push(`${ws.findings_unverified} Unverified`);
    }
    if (ws.findings_false_positive > 0) {
      parts.push(`${ws.findings_false_positive} False Positive`);
    }
    const cls =
      ws.findings_verified > 0
        ? "badge-green"
        : ws.findings_unverified > 0 || ws.findings_inconclusive > 0
        ? "badge-amber"
        : "badge-purple";
    return {
      label: parts.join(" · ") || `${ws.findings_total} Suspected`,
      cls,
    };
  }
  if (ws.commits_analyzed === 0) {
    return { label: "Ready to Analyze", cls: "badge-gray" };
  }
  return {
    label: `${ws.commits_analyzed} Change${ws.commits_analyzed > 1 ? "s" : ""} Analyzed · No Suspected Bugs`,
    cls: "badge-gray",
  };
}

function friendlyFileLabel(path) {
  if (path === "PROJECT_OVERVIEW.md") return "Project Overview";
  if (path === "HISTORY.md") return "Change History";
  if (path === "INDEX.md") return "Table of Contents";
  if (path === "AGENTS.md") return "AI Instructions (Read-Only)";
  if (path.startsWith("components/")) {
    return "Component: " + path.replace("components/", "").replace(".md", "").replace(/-/g, " ");
  }
  return path;
}

function Term({ word, tip }) {
  return (
    <span className="term-tip" title={tip}>
      {word}
    </span>
  );
}

export default function App() {
  // Top-level page: "home" | "new" | "previous" | "results" | "project"
  const [page, setPage] = useState("home");
  const [sysStatus, setSysStatus] = useState(null);
  const [showSysMenu, setShowSysMenu] = useState(false);

  const [workspaces, setWorkspaces] = useState([]);
  const [selectedWs, setSelectedWs] = useState(null);
  const [detail, setDetail] = useState(null);
  const [detailTab, setDetailTab] = useState("overview"); // "overview" | "kb" | "defects" | "advanced"

  // KB, Commit Diff, Log selections
  const [selectedKbPath, setSelectedKbPath] = useState("PROJECT_OVERVIEW.md");
  const [kbRaw, setKbRaw] = useState(false);
  const [selectedCommit, setSelectedCommit] = useState(null);
  const [commitDiff, setCommitDiff] = useState(null);
  const [selectedLog, setSelectedLog] = useState(null);
  const [logContent, setLogContent] = useState("");

  // New Analysis 3-step state
  const [repoInput, setRepoInput] = useState("");
  const [startDate, setStartDate] = useState("");
  const [endDate, setEndDate] = useState("");
  const [maxCommits, setMaxCommits] = useState(5);
  const [previewInfo, setPreviewInfo] = useState(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [confirmStart, setConfirmStart] = useState(false);

  // Advanced auto-replay options
  const [advSteps, setAdvSteps] = useState(3);
  const [advAutoVerify, setAdvAutoVerify] = useState(true);

  // Active background job & errors
  const [activeJob, setActiveJob] = useState(null);
  const [errorMsg, setErrorMsg] = useState("");
  const pollTimer = useRef(null);

  const loadWorkspaces = useCallback(async () => {
    const data = await api("/api/workspaces");
    const list = data.workspaces || [];
    setWorkspaces(list);
    return list;
  }, []);

  const loadDetail = useCallback(async (wsName) => {
    if (!wsName) {
      setDetail(null);
      return null;
    }
    const data = await api(`/api/workspaces/${wsName}`);
    setDetail(data);
    setSelectedKbPath((prev) =>
      data.knowledge_base.some((f) => f.path === prev)
        ? prev
        : data.knowledge_base[0]?.path || ""
    );
    if (data.commits?.length) {
      setSelectedCommit((prev) =>
        data.commits.some((c) => c.sha === prev) ? prev : data.commits[0].sha
      );
    } else {
      setSelectedCommit(null);
      setCommitDiff(null);
    }
    if (data.logs?.length) {
      setSelectedLog((prev) =>
        data.logs.some((l) => l.name === prev) ? prev : data.logs[0].name
      );
    } else {
      setSelectedLog(null);
      setLogContent("");
    }
    return data;
  }, []);

  useEffect(() => {
    api("/api/status").then(setSysStatus).catch(() => {});
    loadWorkspaces().catch((e) => setErrorMsg(e.message));
  }, [loadWorkspaces]);

  useEffect(() => {
    if (selectedWs) {
      loadDetail(selectedWs).catch((e) => setErrorMsg(e.message));
    }
  }, [selectedWs, loadDetail]);

  useEffect(() => {
    if (selectedWs && selectedCommit && detailTab === "advanced") {
      api(`/api/workspaces/${selectedWs}/diff/${selectedCommit}`)
        .then(setCommitDiff)
        .catch(() => setCommitDiff(null));
    }
  }, [selectedWs, selectedCommit, detailTab]);

  useEffect(() => {
    if (selectedWs && selectedLog && detailTab === "advanced") {
      api(`/api/workspaces/${selectedWs}/logs/${selectedLog}`)
        .then((d) => setLogContent(d.content))
        .catch(() => setLogContent(""));
    }
  }, [selectedWs, selectedLog, detailTab]);

  const watchJob = useCallback(
    (job, { openProjectOnFinish = false } = {}) => {
      setActiveJob(job);
      setErrorMsg("");
      if (pollTimer.current) clearInterval(pollTimer.current);

      pollTimer.current = setInterval(async () => {
        try {
          const { job: updated } = await api(`/api/jobs/${job.id}`);
          setActiveJob(updated);
          if (updated.workspace) {
            loadDetail(updated.workspace).catch(() => {});
          }
          if (updated.status !== "running") {
            clearInterval(pollTimer.current);
            pollTimer.current = null;
            await loadWorkspaces();
            const targetWs = updated.result?.workspace || updated.workspace;
            if (targetWs) {
              setSelectedWs(targetWs);
              await loadDetail(targetWs);
              if (openProjectOnFinish && updated.status !== "failed") {
                setPage("project");
                setDetailTab("overview");
              }
            }
          }
        } catch (err) {
          clearInterval(pollTimer.current);
          pollTimer.current = null;
          setErrorMsg(err.message);
        }
      }, 800);
    },
    [loadDetail, loadWorkspaces]
  );

  useEffect(() => () => pollTimer.current && clearInterval(pollTimer.current), []);

  const isRunning = activeJob?.status === "running";

  const openProject = (wsName, tab = "overview") => {
    setSelectedWs(wsName);
    setDetailTab(tab);
    setPage("project");
    setErrorMsg("");
  };

  const handleCheckCommits = async () => {
    setErrorMsg("");
    setPreviewInfo(null);
    setPreviewLoading(true);
    try {
      const info = await api("/api/preview", {
        method: "POST",
        body: JSON.stringify({ repository: repoInput, start: startDate, end: endDate }),
      });
      setPreviewInfo(info);
    } catch (err) {
      setErrorMsg(err.message);
    } finally {
      setPreviewLoading(false);
    }
  };

  const handleConfirmStartAnalysis = async () => {
    setConfirmStart(false);
    setErrorMsg("");
    try {
      const { job } = await api("/api/start-analysis", {
        method: "POST",
        body: JSON.stringify({
          repository: repoInput,
          start: startDate,
          end: endDate,
          max_commits: Number(maxCommits) || 5,
          auto_verify: true,
          expected_total: previewInfo?.commit_count ?? null,
        }),
      });
      watchJob(job, { openProjectOnFinish: true });
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleResumeProject = async (wsName, steps = 5, autoVerifyFlag = true) => {
    setErrorMsg("");
    setSelectedWs(wsName);
    try {
      const { job } = await api(`/api/workspaces/${wsName}/auto-replay`, {
        method: "POST",
        body: JSON.stringify({ max_commits: Number(steps) || 5, auto_verify: autoVerifyFlag }),
      });
      watchJob(job, { openProjectOnFinish: false });
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleNextSingle = async () => {
    if (!selectedWs) return;
    setErrorMsg("");
    try {
      const { job } = await api(`/api/workspaces/${selectedWs}/next`, { method: "POST" });
      watchJob(job);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleVerify = async (findingId = null, includeInconclusive = false) => {
    if (!selectedWs) return;
    setErrorMsg("");
    try {
      const { job } = await api(`/api/workspaces/${selectedWs}/verify`, {
        method: "POST",
        body: JSON.stringify({ finding_id: findingId, include_inconclusive: includeInconclusive }),
      });
      watchJob(job);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  const handleStopJob = async () => {
    if (!activeJob) return;
    try {
      const { job } = await api(`/api/jobs/${activeJob.id}/stop`, { method: "POST" });
      setActiveJob(job);
    } catch (err) {
      setErrorMsg(err.message);
    }
  };

  // Aggregate counts for Homepage & Results
  const totalVerifiedAcrossAll = workspaces.reduce((acc, w) => acc + (w.findings_verified || 0), 0);
  const totalSuspectedAcrossAll = workspaces.reduce((acc, w) => acc + (w.findings_total || 0), 0);
  const totalInconclusiveAcrossAll = workspaces.reduce((acc, w) => acc + (w.findings_inconclusive || 0), 0);
  const totalFalsePosAcrossAll = workspaces.reduce((acc, w) => acc + (w.findings_false_positive || 0), 0);
  const totalFixedAcrossAll = workspaces.reduce((acc, w) => acc + (w.findings_fixed || 0), 0);
  const projectsWithFindings = workspaces.filter((w) => w.findings_total > 0);
  const featuredVerifiedWs = workspaces.find((w) => w.findings_verified > 0) || workspaces[0];

  // Ensure Results page loads the featured verified workspace details
  useEffect(() => {
    if (page === "results" && featuredVerifiedWs && selectedWs !== featuredVerifiedWs.name) {
      setSelectedWs(featuredVerifiedWs.name);
    }
  }, [page, featuredVerifiedWs, selectedWs]);

  const summary = detail?.summary;
  const defects = detail?.defects || [];
  const kbFiles = detail?.knowledge_base || [];
  const activeKbFile = kbFiles.find((f) => f.path === selectedKbPath) || kbFiles[0];
  const verifiedDefects = defects.filter((d) => d.verification_status === "VERIFIED_DEFECT");
  const unverifiedDefects = defects.filter((d) => d.verification_status === "[UNVERIFIED]");
  const inconclusiveDefects = defects.filter((d) => d.verification_status === "INCONCLUSIVE");
  const falsePositiveDefects = defects.filter((d) => d.verification_status === "FALSE_POSITIVE");
  const fixedDefects = defects.filter((d) => d.fix_tracking?.fixed_commit);
  const firstFixed = fixedDefects[0];
  const maxLogTokens = Math.max(1, ...(detail?.logs || []).map((l) => l.tokens || 0));

  const allSystemsReady = sysStatus?.codex_cli && sysStatus?.os_sandbox;

  return (
    <div>
      {/* Clean Top Header */}
      <header className="app-header">
        <div className="app-header-inner">
          <button className="brand-btn" onClick={() => setPage("home")}>
            <div className="brand-logo">AI</div>
            <div className="brand-name">Lifecycle AI Monitor</div>
          </button>

          <nav className="top-nav">
            <button className={`nav-pill ${page === "home" ? "active" : ""}`} onClick={() => setPage("home")}>
              Home
            </button>
            <button className={`nav-pill ${page === "new" ? "active" : ""}`} onClick={() => setPage("new")}>
              New Analysis
            </button>
            <button className={`nav-pill ${page === "previous" ? "active" : ""}`} onClick={() => setPage("previous")}>
              Previous Analyses
            </button>
            <button className={`nav-pill ${page === "results" ? "active" : ""}`} onClick={() => setPage("results")}>
              Results
            </button>
          </nav>

          <div style={{ position: "relative" }}>
            <button className="sys-dot-btn" onClick={() => setShowSysMenu((v) => !v)}>
              <span className={`dot ${allSystemsReady ? "ok" : "warn"}`} />
              {allSystemsReady ? "System Ready" : "Check Status"}
            </button>
            {showSysMenu && (
              <div
                className="card"
                style={{
                  position: "absolute",
                  right: 0,
                  top: "2.4rem",
                  width: 240,
                  padding: "0.85rem 1rem",
                  zIndex: 60,
                  fontSize: "0.82rem",
                }}
              >
                <div style={{ fontWeight: 700, marginBottom: "0.4rem" }}>Local Environment</div>
                <div>Codex AI CLI: {sysStatus?.codex_cli ? "Ready" : "Not found"}</div>
                <div>GitHub Access: {sysStatus?.github_auth ? "Authenticated" : "Public (60/hr)"}</div>
                <div>Test Sandbox: {sysStatus?.os_sandbox ? "macOS Seatbelt" : "Unavailable"}</div>
              </div>
            )}
          </div>
        </div>
      </header>

      <main className="container">
        {errorMsg && (
          <div className="callout callout-red" style={{ display: "flex", justifyContent: "space-between", gap: "1rem" }}>
            <div><strong>Notice: </strong>{errorMsg}</div>
            <button className="btn btn-secondary btn-sm" onClick={() => setErrorMsg("")}>Dismiss</button>
          </div>
        )}

        {/* Active Running Job Progress Banner (shown on any page except Step 2 of New Analysis which has its own) */}
        {activeJob && !(page === "new" && activeJob.kind === "full-analysis") && (
          <div className="progress-card">
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
              <div style={{ fontWeight: 700, fontSize: "1rem" }}>
                {activeJob.status === "running" ? "⏳ Analysis in Progress" : activeJob.status === "failed" ? "⚠️ Analysis Stopped with an Error" : "✅ Analysis Complete"}
              </div>
              <div style={{ display: "flex", gap: "0.5rem" }}>
                {isRunning && (activeJob.kind === "auto-replay" || activeJob.kind === "full-analysis") && (
                  <button className="btn btn-danger btn-sm" onClick={handleStopJob}>
                    Stop After Current Commit
                  </button>
                )}
                {!isRunning && (
                  <button className="btn btn-secondary btn-sm" onClick={() => setActiveJob(null)}>
                    Close
                  </button>
                )}
              </div>
            </div>
            <div className="progress-log">
              {activeJob.lines.map((l, idx) => (
                <div key={idx}>{l.text}</div>
              ))}
            </div>
          </div>
        )}

        {/* ==================== 1. HOMEPAGE ==================== */}
        {page === "home" && (
          <>
            <div className="hero-box">
              <div className="hero-eyebrow">Lifecycle-Aware Software Quality Monitoring</div>
              <h1 className="hero-title">Understand how software evolves and catch bugs earlier.</h1>
              <p className="hero-sub">
                Choose a public GitHub project and a historical date range. The AI reads changes step by step, builds plain-English project documentation, and writes automated tests to verify suspected bugs.
              </p>
            </div>

            <div className="home-cards">
              <button className="home-card" onClick={() => setPage("new")}>
                <div>
                  <div className="home-card-icon" style={{ background: "#eff6ff", color: "#2563eb" }}>+</div>
                  <h2>New Analysis</h2>
                  <p>Paste a GitHub repository link, pick historical dates, and let the AI analyze and verify automatically.</p>
                </div>
                <div className="home-card-footer">
                  <span>Start a 3-step analysis</span>
                  <span>→</span>
                </div>
              </button>

              <button className="home-card" onClick={() => setPage("previous")}>
                <div>
                  <div className="home-card-icon" style={{ background: "#f1f5f9", color: "#0f294a" }}>◷</div>
                  <h2>Previous Analyses</h2>
                  <p>Open any saved repository experiment to read its knowledge base or safely resume an incomplete run.</p>
                </div>
                <div className="home-card-footer">
                  <span>{workspaces.length} saved project{workspaces.length === 1 ? "" : "s"}</span>
                  <span>→</span>
                </div>
              </button>

              <button className="home-card" onClick={() => setPage("results")}>
                <div>
                  <div className="home-card-icon" style={{ background: "#dcfce7", color: "#15803d" }}>✓</div>
                  <h2>Results</h2>
                  <p>See what the AI discovered, including tests that failed before the fix and passed afterward.</p>
                </div>
                <div className="home-card-footer">
                  <span>
                    {totalSuspectedAcrossAll > 0
                      ? `${totalVerifiedAcrossAll} confirmed · ${totalInconclusiveAcrossAll} inconclusive · ${totalSuspectedAcrossAll} suspected`
                      : "View findings"}
                  </span>
                  <span>→</span>
                </div>
              </button>
            </div>
          </>
        )}

        {/* ==================== 2. NEW ANALYSIS (3-STEP WORKFLOW) ==================== */}
        {page === "new" && (
          <>
            <div className="stepper">
              <span className={`step-pill ${!activeJob || activeJob.kind !== "full-analysis" ? "active" : "done"}`}>
                1. Select Repository
              </span>
              <span>→</span>
              <span className={`step-pill ${activeJob?.kind === "full-analysis" && activeJob.status === "running" ? "active" : activeJob?.kind === "full-analysis" && activeJob.status !== "running" ? "done" : ""}`}>
                2. Automatic Analysis
              </span>
              <span>→</span>
              <span className="step-pill">3. View Results</span>
            </div>

            {activeJob?.kind === "full-analysis" ? (
              <div className="progress-card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap" }}>
                  <div>
                    <h2 style={{ color: "var(--navy)" }}>
                      {isRunning ? "Analyzing Historical Project…" : activeJob.status === "failed" ? "Analysis Stopped" : "Analysis Finished"}
                    </h2>
                    <p style={{ color: "var(--text-muted)", fontSize: "0.92rem", marginTop: "0.2rem" }}>
                      The system automatically initializes the snapshot, reads each change, updates the knowledge base, and tests suspected bugs.
                    </p>
                  </div>
                  <div style={{ display: "flex", gap: "0.6rem" }}>
                    {isRunning && (
                      <button className="btn btn-danger" onClick={handleStopJob}>
                        Stop After Current Commit
                      </button>
                    )}
                    {!isRunning && activeJob.workspace && (
                      <button className="btn btn-primary" onClick={() => openProject(activeJob.workspace, "overview")}>
                        View Results →
                      </button>
                    )}
                    {!isRunning && (
                      <button className="btn btn-secondary" onClick={() => setActiveJob(null)}>
                        Start Another
                      </button>
                    )}
                  </div>
                </div>
                <div className="progress-log">
                  {activeJob.lines.map((l, idx) => (
                    <div key={idx}>{l.text}</div>
                  ))}
                </div>
              </div>
            ) : (
              <div className="card">
                <h2 style={{ color: "var(--navy)", marginBottom: "0.35rem" }}>Start a New Historical Analysis</h2>
                <p style={{ color: "var(--text-muted)", marginBottom: "1.3rem" }}>
                  Choose a public GitHub project and time period. Everything runs automatically once you click <strong>Start Analysis</strong>.
                </p>

                <div className="form-stack">
                  <div className="field">
                    <label>Public GitHub Repository URL</label>
                    <input
                      value={repoInput}
                      onChange={(e) => {
                        setRepoInput(e.target.value);
                        setPreviewInfo(null);
                        setConfirmStart(false);
                      }}
                      placeholder="https://github.com/owner/repository"
                    />
                    <div className="field-help">
                      Example:{" "}
                      <button
                        type="button"
                        style={{ background: "none", border: "none", color: "var(--accent)", cursor: "pointer", fontWeight: 600, textDecoration: "underline" }}
                        onClick={() => {
                          setRepoInput("https://github.com/keleshev/schema");
                          setStartDate("2024-06-11");
                          setEndDate("2025-02-28");
                          setPreviewInfo(null);
                          setConfirmStart(false);
                        }}
                      >
                        keleshev/schema (2024-06-11 to 2025-02-28)
                      </button>
                    </div>
                  </div>

                  <div className="form-row-2">
                    <div className="field">
                      <label>Historical Start Date</label>
                      <input
                        type="date"
                        value={startDate}
                        onChange={(e) => {
                          setStartDate(e.target.value);
                          setPreviewInfo(null);
                          setConfirmStart(false);
                        }}
                      />
                      <div className="field-help">
                        Where the Time Machine starts. The AI will only see code that existed on or before this date.
                      </div>
                    </div>

                    <div className="field">
                      <label>Historical End Date</label>
                      <input
                        type="date"
                        value={endDate}
                        onChange={(e) => {
                          setEndDate(e.target.value);
                          setPreviewInfo(null);
                          setConfirmStart(false);
                        }}
                      />
                      <div className="field-help">
                        Where the analysis stops. Changes between the start and end dates are analyzed in order.
                      </div>
                    </div>
                  </div>

                  <div className="field" style={{ maxWidth: 260 }}>
                    <label>Maximum Changes to Analyze</label>
                    <input
                      type="number"
                      min={1}
                      max={25}
                      value={maxCommits}
                      onChange={(e) => setMaxCommits(e.target.value)}
                    />
                    <div className="field-help">Safety cap so a long date range does not run indefinitely.</div>
                  </div>

                  {previewInfo && (
                    <div className="callout callout-blue">
                      <strong>Preview for <code>{previewInfo.repository}</code>:</strong>{" "}
                      Found <strong>{previewInfo.commit_count}</strong> historical change{previewInfo.commit_count === 1 ? "" : "s"} in this date range
                      {previewInfo.commit_count > Number(maxCommits)
                        ? ` (your cap will analyze the first ${maxCommits}).`
                        : "."}
                    </div>
                  )}

                  {confirmStart && (
                    <div className="callout callout-amber">
                      <div style={{ fontWeight: 700, marginBottom: "0.35rem" }}>Confirm Before Starting Codex AI Analysis</div>
                      <p style={{ marginBottom: "0.75rem" }}>
                        This will run real Codex AI analysis{" "}
                        {previewInfo
                          ? `on up to ${Math.min(previewInfo.commit_count, Number(maxCommits))} historical change(s)`
                          : `on up to ${maxCommits} historical change(s)`}
                        {" "}and automatically generate verification tests for any suspected bugs. Each change uses real Codex AI calls and typically takes about a minute. You can safely stop after the current change at any time.
                      </p>
                      <div style={{ display: "flex", gap: "0.6rem", flexWrap: "wrap" }}>
                        <button className="btn btn-primary" onClick={handleConfirmStartAnalysis} disabled={isRunning}>
                          Confirm &amp; Start Analysis
                        </button>
                        <button className="btn btn-secondary" onClick={() => setConfirmStart(false)}>
                          Cancel
                        </button>
                      </div>
                    </div>
                  )}

                  {!confirmStart && (
                    <div style={{ display: "flex", gap: "0.75rem", flexWrap: "wrap", alignItems: "center" }}>
                      <button
                        className="btn btn-primary btn-lg"
                        disabled={!repoInput.trim() || !startDate || !endDate || isRunning}
                        onClick={() => setConfirmStart(true)}
                      >
                        Start Analysis
                      </button>
                      <button
                        className="btn btn-secondary"
                        disabled={!repoInput.trim() || !startDate || !endDate || previewLoading || isRunning}
                        onClick={handleCheckCommits}
                      >
                        {previewLoading ? "Checking…" : "Estimate Commit Count"}
                      </button>
                    </div>
                  )}
                </div>
              </div>
            )}
          </>
        )}

        {/* ==================== 3. PREVIOUS ANALYSES ==================== */}
        {page === "previous" && (
          <>
            <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", flexWrap: "wrap", gap: "1rem" }}>
              <div>
                <h1 style={{ fontSize: "1.6rem", color: "var(--navy)" }}>Previous Analyses</h1>
                <p style={{ color: "var(--text-muted)" }}>
                  Open any saved repository experiment to inspect its results or resume analysis safely.
                </p>
              </div>
              <button className="btn btn-primary" onClick={() => setPage("new")}>
                + New Analysis
              </button>
            </div>

            <div className="project-list">
              {workspaces.length === 0 ? (
                <div className="card">No saved analyses yet. Click <strong>New Analysis</strong> to begin.</div>
              ) : (
                workspaces.map((ws) => {
                  const st = workspaceStatusInfo(ws);
                  return (
                    <div key={ws.name} className="project-row">
                      <div>
                        <div className="project-title">
                          <span>{ws.repository}</span>
                          <span className={`badge ${st.cls}`}>{st.label}</span>
                        </div>
                        <div className="project-sub">
                          Dates: {ws.start?.slice(0, 10)} to {ws.end?.slice(0, 10)} · {ws.commits_analyzed} change{ws.commits_analyzed === 1 ? "" : "s"} analyzed · Saved in <code>{ws.name}</code>
                        </div>
                      </div>
                      <div style={{ display: "flex", gap: "0.55rem", flexWrap: "wrap" }}>
                        <button className="btn btn-primary btn-sm" onClick={() => openProject(ws.name, "overview")}>
                          Open Results
                        </button>
                        <button
                          className="btn btn-secondary btn-sm"
                          disabled={isRunning}
                          onClick={() => {
                            openProject(ws.name, "overview");
                            handleResumeProject(ws.name, 3, true);
                          }}
                        >
                          Resume Analysis
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </div>
          </>
        )}

        {/* ==================== 4. RESULTS (CROSS-PROJECT DISCOVERIES) ==================== */}
        {page === "results" && (
          <>
            <div>
              <h1 style={{ fontSize: "1.6rem", color: "var(--navy)" }}>AI Discoveries &amp; Verified Results</h1>
              <p style={{ color: "var(--text-muted)" }}>
                Real experimental outcomes across your saved repositories, clearly separating test-confirmed bugs from unverified suspicions.
              </p>
            </div>

            <div className="stat-grid" style={{ gridTemplateColumns: "repeat(auto-fit, minmax(175px, 1fr))" }}>
              <div className="stat-card">
                <div className="stat-val">{totalSuspectedAcrossAll}</div>
                <div className="stat-label">Total Suspected Bugs</div>
              </div>
              <div className="stat-card">
                <div className="stat-val" style={{ color: "var(--green)" }}>{totalVerifiedAcrossAll}</div>
                <div className="stat-label">Confirmed by Test</div>
              </div>
              <div className="stat-card">
                <div className="stat-val" style={{ color: totalInconclusiveAcrossAll ? "var(--amber)" : "var(--text-muted)" }}>
                  {totalInconclusiveAcrossAll}
                </div>
                <div className="stat-label">Inconclusive Tests</div>
              </div>
              <div className="stat-card">
                <div className="stat-val" style={{ color: "var(--purple)" }}>{totalFalsePosAcrossAll}</div>
                <div className="stat-label">False Positives</div>
              </div>
              <div className="stat-card">
                <div className="stat-val" style={{ color: "var(--accent)" }}>{totalFixedAcrossAll}</div>
                <div className="stat-label">Historically Fixed</div>
              </div>
            </div>

            {projectsWithFindings.length === 0 ? (
              <div className="card">
                No suspected bugs have been detected yet. Start a new analysis or open an existing project to continue.
              </div>
            ) : (
              projectsWithFindings.map((ws) => (
                <div key={ws.name} className="card">
                  <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap", marginBottom: "0.75rem" }}>
                    <div>
                      <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap" }}>
                        <h2 style={{ color: "var(--navy)", fontSize: "1.25rem" }}>{ws.repository}</h2>
                        <span className={`badge ${workspaceStatusInfo(ws).cls}`}>
                          {workspaceStatusInfo(ws).label}
                        </span>
                      </div>
                      <div style={{ fontSize: "0.86rem", color: "var(--text-muted)", marginTop: "0.2rem" }}>
                        Historical window: {ws.start?.slice(0, 10)} to {ws.end?.slice(0, 10)} · {ws.findings_total} suspected ({ws.findings_verified} confirmed, {ws.findings_inconclusive} inconclusive, {ws.findings_false_positive} false positive, {ws.findings_fixed} fixed)
                      </div>
                    </div>
                    <button className="btn btn-primary btn-sm" onClick={() => openProject(ws.name, "defects")}>
                      Inspect Full Evidence →
                    </button>
                  </div>

                  {detail?.summary?.name === ws.name && detail.defects.map((d) => {
                    const st = plainDefectStatus(d.verification_status);
                    const fix = d.fix_tracking || {};
                    return (
                      <div key={d.id} style={{ borderTop: "1px solid var(--border)", paddingTop: "0.9rem", marginTop: "0.5rem" }}>
                        <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap", marginBottom: "0.4rem" }}>
                          <strong style={{ fontSize: "1.05rem" }}>{d.title}</strong>
                          <span className={`badge ${st.cls}`}>{st.label}</span>
                        </div>
                        <p style={{ color: "var(--text-muted)", fontSize: "0.94rem" }}>{d.description}</p>

                        <div className="ba-strip">
                          <div className={`ba-item ${d.initial_test?.status === "FAIL" ? "fail" : ""}`}>
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>BEFORE HISTORICAL FIX</div>
                            <div style={{ fontWeight: 800, marginTop: "0.2rem", color: d.initial_test?.status === "FAIL" ? "var(--red)" : "var(--text)" }}>
                              {d.initial_test?.status === "FAIL" ? "Test Failed (Bug Reproduced)" : d.initial_test?.status || "Not Tested"}
                            </div>
                          </div>
                          <div className={`ba-item ${fix.post_fix_test?.status === "PASS" ? "pass" : ""}`}>
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>AFTER HISTORICAL FIX</div>
                            <div style={{ fontWeight: 800, marginTop: "0.2rem", color: fix.post_fix_test?.status === "PASS" ? "var(--green)" : "var(--text-muted)" }}>
                              {fix.post_fix_test?.status === "PASS" ? "Same Test Passed (Fix Verified)" : "Not Fixed Yet"}
                            </div>
                          </div>
                          <div className="ba-item lead">
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>DETECTION LEAD TIME</div>
                            <div style={{ fontWeight: 800, marginTop: "0.2rem", color: "var(--navy)" }}>
                              {fix.fixed_commit
                                ? `Detected ${fix.commits_to_fix} commit / ${fix.days_to_fix} days before the historical fix`
                                : "Awaiting historical fix"}
                            </div>
                          </div>
                        </div>
                      </div>
                    );
                  })}
                </div>
              ))
            )}
          </>
        )}

        {/* ==================== 5. PROJECT DETAIL VIEW ==================== */}
        {page === "project" && summary && (
          <>
            <div className="card" style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "1rem", flexWrap: "wrap" }}>
              <div>
                <div style={{ display: "flex", alignItems: "center", gap: "0.6rem", flexWrap: "wrap" }}>
                  <h1 style={{ fontSize: "1.45rem", color: "var(--navy)" }}>{summary.repository}</h1>
                  <span className={`badge ${workspaceStatusInfo(summary).cls}`}>
                    {workspaceStatusInfo(summary).label}
                  </span>
                </div>
                <div style={{ fontSize: "0.88rem", color: "var(--text-muted)", marginTop: "0.25rem" }}>
                  Historical dates: {summary.start?.slice(0, 10)} to {summary.end?.slice(0, 10)} · {summary.commits_analyzed} change{summary.commits_analyzed === 1 ? "" : "s"} analyzed
                </div>
              </div>

              <div style={{ display: "flex", gap: "0.55rem", flexWrap: "wrap" }}>
                <button
                  className="btn btn-primary btn-sm"
                  disabled={isRunning}
                  onClick={() => handleResumeProject(summary.name, 3, true)}
                >
                  Resume Analysis
                </button>
                <button className="btn btn-secondary btn-sm" onClick={() => setPage("previous")}>
                  All Projects
                </button>
              </div>
            </div>

            <div className="detail-tabs">
              <button className={`detail-tab ${detailTab === "overview" ? "active" : ""}`} onClick={() => setDetailTab("overview")}>
                Overview &amp; Results
              </button>
              <button className={`detail-tab ${detailTab === "kb" ? "active" : ""}`} onClick={() => setDetailTab("kb")}>
                Knowledge Base ({kbFiles.length})
              </button>
              <button className={`detail-tab ${detailTab === "defects" ? "active" : ""}`} onClick={() => setDetailTab("defects")}>
                Defects &amp; Tests ({defects.length})
              </button>
              <button className={`detail-tab ${detailTab === "advanced" ? "active" : ""}`} onClick={() => setDetailTab("advanced")}>
                Advanced
              </button>
            </div>

            {/* PROJECT TAB 1: OVERVIEW & RESULTS */}
            {detailTab === "overview" && (
              <>
                <div className="stat-grid">
                  <div className="stat-card">
                    <div className="stat-val">{summary.commits_analyzed}</div>
                    <div className="stat-label">
                      Historical <Term word="Commits" tip="Individual code changes recorded in the project's Git history." /> Analyzed
                    </div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-val" style={{ color: verifiedDefects.length ? "var(--green)" : inconclusiveDefects.length ? "var(--amber)" : "var(--navy)" }}>
                      {defects.length} Suspected · {verifiedDefects.length} Confirmed
                    </div>
                    <div className="stat-label">
                      {inconclusiveDefects.length} inconclusive · {unverifiedDefects.length} unverified · {falsePositiveDefects.length} false positive · {fixedDefects.length} fixed
                    </div>
                  </div>
                  <div className="stat-card">
                    <div className="stat-val" style={{ fontSize: "1.12rem", color: firstFixed ? "var(--accent)" : "var(--text-muted)" }}>
                      {firstFixed
                        ? `Detected ${firstFixed.fix_tracking.commits_to_fix} commit / ${firstFixed.fix_tracking.days_to_fix} days before the historical fix`
                        : "No historical fix verified yet"}
                    </div>
                    <div className="stat-label">
                      <Term word="Detection Lead Time" tip="How many commits and days before the developers' fix our AI caught the bug." />
                    </div>
                  </div>
                </div>

                {defects.length === 0 ? (
                  <div className="card">
                    <h3 style={{ color: "var(--navy)", marginBottom: "0.4rem" }}>What the AI Found</h3>
                    <p style={{ color: "var(--text-muted)" }}>
                      The AI analyzed {summary.commits_analyzed} historical change{summary.commits_analyzed === 1 ? "" : "s"} and updated the project's{" "}
                      <Term word="Knowledge Base" tip="Living Markdown documentation describing the project's architecture, components, and change history." />,
                      with no suspected functional bugs recorded so far.
                    </p>
                  </div>
                ) : (
                  defects.map((d) => {
                    const st = plainDefectStatus(d.verification_status);
                    const fix = d.fix_tracking || {};
                    return (
                      <div key={d.id} className="card">
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: "0.75rem", flexWrap: "wrap", marginBottom: "0.5rem" }}>
                          <h3 style={{ color: "var(--navy)", fontSize: "1.15rem" }}>{d.title}</h3>
                          <span className={`badge ${st.cls}`}>{st.label}</span>
                        </div>
                        <p style={{ color: "var(--text-muted)", marginBottom: "0.75rem" }}>{d.description}</p>

                        <div className="ba-strip">
                          <div className={`ba-item ${d.initial_test?.status === "FAIL" ? "fail" : ""}`}>
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>
                              BEFORE FIX ({d.detection_date?.slice(0, 10)})
                            </div>
                            <div style={{ fontWeight: 800, marginTop: "0.25rem", color: d.initial_test?.status === "FAIL" ? "var(--red)" : d.initial_test?.status === "INCONCLUSIVE" ? "var(--amber)" : "var(--text)" }}>
                              {d.initial_test?.status === "FAIL"
                                ? "Regression Test Failed — Bug Reproduced"
                                : d.initial_test?.status === "PASS"
                                ? "Test Passed — Not a Bug"
                                : d.initial_test?.status === "INCONCLUSIVE"
                                ? `Inconclusive — ${d.initial_test.reason || "Environment prevented execution"}`
                                : "Not Verified Yet"}
                            </div>
                          </div>

                          <div className={`ba-item ${fix.post_fix_test?.status === "PASS" ? "pass" : ""}`}>
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>
                              AFTER FIX ({fix.fixed_date ? fix.fixed_date.slice(0, 10) : "Pending"})
                            </div>
                            <div style={{ fontWeight: 800, marginTop: "0.25rem", color: fix.post_fix_test?.status === "PASS" ? "var(--green)" : "var(--text-muted)" }}>
                              {fix.post_fix_test?.status === "PASS"
                                ? "Same Test Passed — Fix Confirmed"
                                : "Waiting for fixing change"}
                            </div>
                          </div>

                          <div className="ba-item lead">
                            <div style={{ fontSize: "0.75rem", fontWeight: 700, color: "var(--text-muted)" }}>
                              HOW EARLY IT WAS CAUGHT
                            </div>
                            <div style={{ fontWeight: 800, marginTop: "0.25rem", color: "var(--navy)" }}>
                              {fix.fixed_commit
                                ? `Detected ${fix.commits_to_fix} commit / ${fix.days_to_fix} days before the historical fix`
                                : "Pending fix"}
                            </div>
                          </div>
                        </div>

                        <div style={{ marginTop: "0.9rem", display: "flex", gap: "0.6rem", flexWrap: "wrap" }}>
                          <button className="btn btn-secondary btn-sm" onClick={() => setDetailTab("defects")}>
                            View Generated Test &amp; Evidence
                          </button>
                          {(d.verification_status === "[UNVERIFIED]" || d.verification_status === "INCONCLUSIVE") && (
                            <button
                              className="btn btn-success btn-sm"
                              disabled={isRunning}
                              onClick={() => handleVerify(d.id, d.verification_status === "INCONCLUSIVE")}
                            >
                              {d.verification_status === "INCONCLUSIVE" ? "Rerun Verification Test" : "Generate & Run Verification Test"}
                            </button>
                          )}
                        </div>
                      </div>
                    );
                  })
                )}

                <div className="glossary-bar">
                  <strong>Quick Guide (hover terms):</strong>
                  <Term word="Knowledge Base" tip="Plain-English documentation the AI updates incrementally after each commit." />
                  <span>·</span>
                  <Term word="Commit" tip="A single historical code change saved by the project's developers." />
                  <span>·</span>
                  <Term word="Regression Test" tip="An isolated Python test written by the AI to prove whether a suspected bug actually fails." />
                  <span>·</span>
                  <Term word="Detection Lead Time" tip="How many commits and days before the developers' fix our AI identified the bug." />
                </div>
              </>
            )}

            {/* PROJECT TAB 2: KNOWLEDGE BASE */}
            {detailTab === "kb" && (
              <div className="card">
                <div style={{ display: "flex", justifyContent: "space-between", alignItems: "center", marginBottom: "1rem", flexWrap: "wrap", gap: "0.5rem" }}>
                  <div>
                    <h2 style={{ color: "var(--navy)", fontSize: "1.2rem" }}>Project Knowledge Base</h2>
                    <p style={{ fontSize: "0.86rem", color: "var(--text-muted)" }}>
                      Living documentation built and updated incrementally by the AI as the project evolved.
                    </p>
                  </div>
                  <button className="btn btn-secondary btn-sm" onClick={() => setKbRaw((v) => !v)}>
                    {kbRaw ? "Formatted View" : "Raw Markdown"}
                  </button>
                </div>

                <div className="split-view">
                  <div className="file-list">
                    {kbFiles.map((f) => (
                      <button
                        key={f.path}
                        className={`file-btn ${activeKbFile?.path === f.path ? "active" : ""}`}
                        onClick={() => setSelectedKbPath(f.path)}
                      >
                        <span>{friendlyFileLabel(f.path)}</span>
                      </button>
                    ))}
                  </div>
                  <div className="card" style={{ background: "var(--surface-alt)", boxShadow: "none" }}>
                    {activeKbFile ? (
                      kbRaw ? (
                        <pre className="code-block">{activeKbFile.content}</pre>
                      ) : (
                        <MarkdownView text={activeKbFile.content} />
                      )
                    ) : (
                      <p>No knowledge-base pages found.</p>
                    )}
                  </div>
                </div>
              </div>
            )}

            {/* PROJECT TAB 3: DEFECTS & TESTS */}
            {detailTab === "defects" && (
              <div style={{ display: "flex", flexDirection: "column", gap: "1rem" }}>
                {defects.length === 0 ? (
                  <div className="card">No suspected defects have been recorded for this project yet.</div>
                ) : (
                  defects.map((d) => {
                    const st = plainDefectStatus(d.verification_status);
                    const fix = d.fix_tracking || {};
                    const initTest = d.initial_test;
                    return (
                      <div key={d.id} className="card" style={{ display: "flex", flexDirection: "column", gap: "0.95rem" }}>
                        <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: "0.75rem", flexWrap: "wrap" }}>
                          <div>
                            <div style={{ display: "flex", alignItems: "center", gap: "0.55rem", flexWrap: "wrap" }}>
                              <strong style={{ fontSize: "1.1rem", color: "var(--navy)" }}>{d.title}</strong>
                              <span className={`badge ${st.cls}`}>{st.label}</span>
                            </div>
                            <div style={{ fontSize: "0.84rem", color: "var(--text-muted)", marginTop: "0.2rem" }}>
                              ID: <code>{d.id}</code> · Detected on {d.detection_date?.slice(0, 10)}
                            </div>
                          </div>
                          {(d.verification_status === "[UNVERIFIED]" || d.verification_status === "INCONCLUSIVE") && (
                            <button
                              className="btn btn-success btn-sm"
                              disabled={isRunning}
                              onClick={() => handleVerify(d.id, d.verification_status === "INCONCLUSIVE")}
                            >
                              {d.verification_status === "INCONCLUSIVE" ? "Rerun Verification Test" : "Generate & Run Verification Test"}
                            </button>
                          )}
                        </div>

                        <p style={{ fontSize: "0.95rem" }}>{d.description}</p>

                        <div className="form-row-2">
                          <div className="ba-item">
                            <strong>Evidence Observed</strong>
                            <p style={{ fontSize: "0.88rem", color: "var(--text-muted)", marginTop: "0.3rem" }}>{d.evidence}</p>
                          </div>
                          <div className="ba-item">
                            <strong>Expected Behavior</strong>
                            <p style={{ fontSize: "0.88rem", color: "var(--text-muted)", marginTop: "0.3rem" }}>{d.expected_behavior}</p>
                          </div>
                        </div>

                        {d.affected_files?.length > 0 && (
                          <div style={{ fontSize: "0.86rem", color: "var(--text-muted)" }}>
                            <strong>Affected Files: </strong>
                            {d.affected_files.map((af, idx) => (
                              <span key={idx} style={{ marginRight: "0.6rem" }}>
                                <code>{typeof af === "string" ? af : af.path}</code>
                              </span>
                            ))}
                          </div>
                        )}

                        {d.generated_test_code && (
                          <div>
                            <div style={{ fontWeight: 700, fontSize: "0.88rem", marginBottom: "0.4rem" }}>
                              Generated Python Regression Test (<code>{initTest?.test_file}</code>)
                            </div>
                            <pre className="code-block">{d.generated_test_code}</pre>
                          </div>
                        )}

                        {initTest?.stderr && (
                          <details>
                            <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.88rem" }}>
                              Before-Fix Test Output ({initTest.status}, sandbox: {initTest.sandbox_mode})
                            </summary>
                            <pre className="code-block" style={{ marginTop: "0.45rem" }}>{initTest.stderr}</pre>
                          </details>
                        )}

                        {fix.post_fix_test?.stderr && (
                          <details>
                            <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.88rem" }}>
                              After-Fix Test Output ({fix.post_fix_test.status}, fixed {fix.fixed_date?.slice(0, 10)})
                            </summary>
                            <pre className="code-block" style={{ marginTop: "0.45rem" }}>{fix.post_fix_test.stderr}</pre>
                          </details>
                        )}
                      </div>
                    );
                  })
                )}
              </div>
            )}

            {/* PROJECT TAB 4: ADVANCED (ALL TECHNICAL CONTROLS PRESERVED) */}
            {detailTab === "advanced" && (
              <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
                <div className="card">
                  <h3 style={{ color: "var(--navy)", marginBottom: "0.35rem" }}>Manual Replay &amp; Verification Controls</h3>
                  <p style={{ fontSize: "0.86rem", color: "var(--text-muted)", marginBottom: "0.9rem" }}>
                    Workspace: <code>{summary.name}</code> · Starting SHA: <code>{summary.starting_commit?.slice(0, 7)}</code> ·
                    Current Cursor: <code>{(summary.last_replayed_commit || summary.starting_commit || "").slice(0, 7)}</code> ·
                    Total Codex Tokens: <strong>{summary.total_tokens.toLocaleString()}</strong>
                  </p>
                  <div style={{ display: "flex", gap: "0.65rem", flexWrap: "wrap", alignItems: "center" }}>
                    <button className="btn btn-primary btn-sm" disabled={isRunning} onClick={handleNextSingle}>
                      Analyze Next Change (1 Commit)
                    </button>
                    <label style={{ fontSize: "0.84rem", display: "inline-flex", alignItems: "center", gap: "0.35rem" }}>
                      Steps:
                      <input
                        type="number"
                        min={1}
                        max={25}
                        value={advSteps}
                        onChange={(e) => setAdvSteps(e.target.value)}
                        style={{ width: 52, padding: "0.25rem 0.4rem", borderRadius: 6, border: "1px solid var(--border-strong)" }}
                      />
                    </label>
                    <label style={{ fontSize: "0.84rem", display: "inline-flex", alignItems: "center", gap: "0.3rem" }}>
                      <input
                        type="checkbox"
                        checked={advAutoVerify}
                        onChange={(e) => setAdvAutoVerify(e.target.checked)}
                      />
                      Auto-verify new findings
                    </label>
                    <button
                      className="btn btn-secondary btn-sm"
                      disabled={isRunning}
                      onClick={() => handleResumeProject(summary.name, advSteps, advAutoVerify)}
                    >
                      Run Auto-Replay
                    </button>
                    <button
                      className="btn btn-success btn-sm"
                      disabled={isRunning || unverifiedDefects.length === 0}
                      onClick={() => handleVerify(null)}
                    >
                      Verify Unverified ({unverifiedDefects.length})
                    </button>
                  </div>
                </div>

                {/* Commit Timeline & Diffs */}
                <div className="card">
                  <h3 style={{ color: "var(--navy)", marginBottom: "0.8rem" }}>Commit History &amp; Git Diffs</h3>
                  <div className="split-view">
                    <div className="file-list">
                      {detail.commits.map((c) => (
                        <button
                          key={c.sha}
                          className={`file-btn ${selectedCommit === c.sha ? "active" : ""}`}
                          onClick={() => setSelectedCommit(c.sha)}
                          style={{ flexDirection: "column", alignItems: "flex-start" }}
                        >
                          <div style={{ fontWeight: 700, fontFamily: "monospace" }}>{c.short_sha} · {c.date.slice(0, 10)}</div>
                          <div style={{ fontSize: "0.76rem", opacity: 0.85 }}>{c.subject.slice(0, 50)}</div>
                        </button>
                      ))}
                    </div>
                    <div style={{ display: "flex", flexDirection: "column", gap: "0.8rem", minWidth: 0 }}>
                      <div>
                        <div style={{ fontWeight: 700, fontSize: "0.84rem", marginBottom: "0.35rem" }}>Knowledge-Base Diff</div>
                        <DiffBlock text={commitDiff?.kb_diff || "Select a commit to view its diff."} />
                      </div>
                      <details>
                        <summary style={{ cursor: "pointer", fontWeight: 600, fontSize: "0.84rem" }}>Repository Source Diff</summary>
                        <div style={{ marginTop: "0.45rem" }}>
                          <DiffBlock text={commitDiff?.repo_diff || ""} />
                        </div>
                      </details>
                    </div>
                  </div>
                </div>

                {/* Codex Execution Logs & Token Usage */}
                <div className="card">
                  <h3 style={{ color: "var(--navy)", marginBottom: "0.8rem" }}>
                    Codex Execution Logs &amp; Token Usage ({detail.total_tokens.toLocaleString()} total tokens)
                  </h3>
                  <div className="split-view">
                    <div className="file-list">
                      {detail.logs.map((l) => (
                        <button
                          key={l.name}
                          className={`file-btn ${selectedLog === l.name ? "active" : ""}`}
                          onClick={() => setSelectedLog(l.name)}
                          style={{ flexDirection: "column", alignItems: "stretch", gap: "0.3rem" }}
                        >
                          <div style={{ display: "flex", justifyContent: "space-between", fontFamily: "monospace", fontSize: "0.76rem" }}>
                            <span style={{ overflow: "hidden", textOverflow: "ellipsis" }}>{l.name}</span>
                            <strong>{l.tokens.toLocaleString()}</strong>
                          </div>
                          <div className="bar-track">
                            <div className="bar-fill" style={{ width: `${Math.max(4, Math.round((l.tokens / maxLogTokens) * 100))}%` }} />
                          </div>
                        </button>
                      ))}
                    </div>
                    <pre className="code-block" style={{ maxHeight: 460 }}>
                      {logContent || "Select a log file to inspect raw Codex output."}
                    </pre>
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </main>
    </div>
  );
}
