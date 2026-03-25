(() => {
  const $ = (id) => document.getElementById(id);

  let lastGapCard = null;
  let lastPauseId = null;
  let lastBlueprint = "";
  let lastScopeMirror = null;

  function setLoading(btn, on) {
    if (!btn) return;
    btn.classList.toggle("is-loading", on);
    btn.disabled = on;
    if (on) {
      btn.dataset.originalText = btn.textContent;
      btn.textContent = "Processing...";
    } else {
      btn.textContent = btn.dataset.originalText || "Submit";
    }
  }

  function setActiveStep(stepNumber) {
    document.querySelectorAll('.pipeline__item').forEach((item, idx) => {
      if (idx + 1 <= stepNumber) {
        item.classList.add('active');
      } else {
        item.classList.remove('active');
      }
    });
  }

  function show(el, html, cls) {
    el.hidden = false;
    el.className = "status " + (cls || "");
    el.innerHTML = html;
    el.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }

  function hide(el) {
    el.hidden = true;
    el.innerHTML = "";
  }

  async function apiJson(path, options = {}) {
    const headers = { ...options.headers };
    if (options.body != null && typeof options.body === "string" && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    const res = await fetch(path, { ...options, headers });
    const text = await res.text();
    let data;
    try {
      data = text ? JSON.parse(text) : null;
    } catch {
      data = text;
    }
    if (!res.ok) {
      const detail = data && typeof data === "object" && "detail" in data ? data.detail : data;
      const msg = typeof detail === "string" ? detail : JSON.stringify(detail || text);
      throw new Error(msg || res.statusText);
    }
    return data;
  }

  function escapeHtml(s) {
    const d = document.createElement("div");
    d.textContent = s;
    return d.innerHTML;
  }

  function renderGapCard(gap) {
    if (!gap || typeof gap !== "object") return "<p>No gap card.</p>";
    return Object.entries(gap)
      .map(([k, v]) => `<div style="margin-bottom:0.5rem;"><strong style="color:var(--primary); font-size:0.8rem;">${escapeHtml(k)}:</strong> <span style="font-size:0.9rem;">${escapeHtml(String(v))}</span></div>`)
      .join("");
  }

  function pingHealth() {
    const pill = $("health-pill");
    apiJson("/health")
      .then(() => {
        pill.textContent = "Neural Link Active";
        pill.style.color = "var(--ok)";
      })
      .catch(() => {
        pill.textContent = "Neural Link Offline";
        pill.style.color = "var(--err)";
      });
  }

  $("btn-new-session-sidebar").addEventListener("click", () => {
    $("session-id").value = crypto.randomUUID();
    document.querySelectorAll(".history-item").forEach(i => i.classList.remove("active"));
    setActiveStep(1);
    // Optionally clear outputs
    hide($("tier1-output"));
    hide($("tier2-output"));
    hide($("director-output"));
    $("blueprint-chat-section").hidden = true;
  });

  // Some templates may omit the secondary "new session" button.
  const _newSessionBtn = $("btn-new-session");
  if (_newSessionBtn) {
    _newSessionBtn.addEventListener("click", () => {
      $("btn-new-session-sidebar")?.click();
    });
  }

  $("btn-tier1").addEventListener("click", async () => {
    const sessionId = $("session-id").value.trim();
    const userPrompt = $("user-prompt").value.trim();
    const st = $("tier1-status");
    const out = $("tier1-output");
    hide(out);
    // Skill-Loom only UI: block Tier1 execution to avoid long/hanging calls.
    show(st, "Tier 1 Arena is disabled in Skill-Loom mode. Use 'Run Skill-Loom'.", "error");
    return;
    if (!sessionId || !userPrompt) {
      show(st, "Session ID and prompt are required.", "error");
      return;
    }
    show(st, "Council is debating in the Arena...", "pending");
    setLoading($("btn-tier1"), true);
    setActiveStep(1);
    try {
      const data = await apiJson("/tier1/run", {
        method: "POST",
        body: JSON.stringify({ session_id: sessionId, user_prompt: userPrompt }),
      });
      lastGapCard = data.gap_card;
      show(st, "Tier 1 Completed. Concepts captured.", "ok");
      out.hidden = false;
      out.innerHTML = `<h3>Gap Card Discovery</h3>${renderGapCard(data.gap_card)}`;
      $("tier1-extra-actions").hidden = false;
      setActiveStep(2);
      refreshHistory(); // Update sidebar
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading($("btn-tier1"), false);
    }
  });

  $("btn-tier2").addEventListener("click", async () => {
    const sessionId = $("session-id").value.trim();
    const projectName = $("project-name").value.trim() || "council_project";
    const userPrompt = $("user-prompt").value.trim();
    const blueprintVersion = parseInt($("blueprint-version").value, 10) || 1;
    const st = $("tier2-status");
    const out = $("tier2-output");
    hide(out);

    // Skill-Loom only UI: block Tier2 execution.
    show(st, "Tier 2 Scaling is disabled in Skill-Loom mode. Use 'Run Skill-Loom'.", "error");
    return;
    
    let gapCard = lastGapCard;
    const override = $("gap-override").value.trim();
    if (override) {
      try { gapCard = JSON.parse(override); } catch { show(st, "Invalid JSON in override.", "error"); return; }
    }
    
    if (!sessionId || !gapCard) {
      show(st, "Session ID and Gap Card are required.", "error");
      return;
    }
    
    show(st, "Builders are scaling the concepts...", "pending");
    setLoading($("btn-tier2"), true);
    setActiveStep(2);
    try {
      const data = await apiJson("/tier2/run", {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId,
          project_name: projectName,
          user_prompt: userPrompt,
          gap_card: gapCard,
          blueprint_version: blueprintVersion,
        }),
      });
      lastPauseId = data.pause_id;
      show(st, "Scaling Paused. Director review required.", "ok");
      out.hidden = false;
      out.innerHTML = `<h3>Draft Preview</h3><p style="font-size:0.8rem; color:var(--text-muted); mb-4;">Pause ID: ${data.pause_id}</p><div class="json-block">${escapeHtml(data.current_draft.slice(0, 500))}...</div>`;
      $("tier2-extra-actions").hidden = false;
      setActiveStep(3);
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading($("btn-tier2"), false);
    }
  });

  $("btn-director").addEventListener("click", async () => {
    const st = $("director-status");
    const out = $("director-output");
    hide(out);

    // Skill-Loom only UI: block Director step.
    show(st, "Director step is disabled in Skill-Loom mode.", "error");
    return;
    if (!lastPauseId) { show(st, "No active session found.", "error"); return; }
    
    show(st, "Committing blueprint to disk...", "pending");
    setLoading($("btn-director"), true);
    setActiveStep(3);
    try {
      const data = await apiJson("/tier2/director", {
        method: "POST",
        body: JSON.stringify({
          pause_id: lastPauseId,
          director_input: $("director-input").value,
          run_scope_mirror: $("run-scope-mirror").checked,
        }),
      });
      show(st, "Blueprint Finalized.", "ok");
      out.hidden = false;
      out.innerHTML = `<h3>Project Finalized</h3><p>Path: <code style="color:var(--primary);">${data.project_blueprint_path}</code></p>`;
      lastScopeMirror = data.scope_mirror || null;
      $("blueprint-chat-section").hidden = false;
      const extra = $("director-extra-actions");
      if (extra) {
        extra.hidden = !lastScopeMirror;
        $("btn-view-evolution").hidden = !lastScopeMirror;
      }
      setActiveStep(4);
      refreshHistory(); // Update sidebar
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading($("btn-director"), false);
    }
  });

  function openAuxPanel(title, html) {
    const aux = $("aux-panel");
    const content = $("aux-content");
    const auxTitle = $("aux-title");
    const closeBtn = $("btn-close-aux");
    if (!aux || !content || !auxTitle) return;
    auxTitle.textContent = title;
    content.innerHTML = html || "<p>No data.</p>";
    aux.hidden = false;
  }

  function renderEvolutionSummary(scope) {
    if (!scope || typeof scope !== "object") return "<p>No SCOPE report returned.</p>";
    const reports = Array.isArray(scope.reports) ? scope.reports : [];

    const items = reports.map((r, idx) => {
      const aid = r?.agent_id || "unknown";
      const before = r?.ideology_before || "No prior ideology.";
      const after = r?.ideology_after || "No evolution recorded.";
      const lesson = r?.major_lesson || "N/A";
      const updated = r?.updated;
      const drift = r?.drift_rejected;
      
      const statusClass = updated ? "status-ok" : (drift ? "status-err" : "");
      const statusLabel = updated ? "EVOLVED" : (drift ? "DRIFT REJECTED" : "UNCHANGED");

      return `
        <div class="evolution-item" style="margin-bottom:2.5rem; border-bottom:1px solid var(--border); padding-bottom:1.5rem;">
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:1rem;">
            <h3 style="margin:0; color:var(--primary); font-size:1.1rem;">${escapeHtml(aid)} <span style="font-size:0.8rem; font-weight:normal; opacity:0.7;">(v${r.version_before} → v${r.version_after})</span></h3>
            <span class="endpoint-chip ${statusClass}"><code>${statusLabel}</code></span>
          </div>
          <div style="background:rgba(255,255,255,0.03); padding:0.75rem; border-radius:4px; margin-bottom:1rem; font-size:0.85rem; border-left:3px solid var(--primary);">
            <strong>Lesson:</strong> ${escapeHtml(lesson)}
          </div>
          <div class="evolution-grid" style="display:grid; grid-template-columns: 1fr 1fr; gap:1.5rem;">
            <div>
              <div style="font-size:0.7rem; text-transform:uppercase; color:var(--text-muted); margin-bottom:0.4rem;">Before</div>
              <div class="json-block" style="font-size:0.8rem; opacity:0.8; height:200px; overflow-y:auto;">${escapeHtml(before)}</div>
            </div>
            <div>
              <div style="font-size:0.7rem; text-transform:uppercase; color:var(--primary); margin-bottom:0.4rem;">After</div>
              <div class="json-block" style="font-size:0.8rem; height:200px; overflow-y:auto; border-color:var(--primary);">${escapeHtml(after)}</div>
            </div>
          </div>
        </div>
      `;
    }).join("");

    return `
      <div style="padding:1rem;">
        <p style="font-size:0.9rem; color:var(--text-muted); margin-bottom:2rem;">
          Comparing DNA before and after the <strong>SCOPE Mirror</strong> cognitive autopsy.
        </p>
        ${items || "<p>No reports found.</p>"}
      </div>
    `;
  }

  function renderScopeSummary(scope) {
    if (!scope || typeof scope !== "object") return "<p>No SCOPE report returned.</p>";
    const reports = Array.isArray(scope.reports) ? scope.reports : [];
    const updated = reports.filter(r => r.updated).length;
    const driftRejected = reports.filter(r => r.drift_rejected).length;

    const lines = reports.map((r, idx) => {
      const aid = r?.agent_id || "unknown";
      const lesson = (r?.major_lesson || "").toString().trim();
      const updatedFlag = r?.updated === true;
      const driftFlag = r?.drift_rejected === true;
      const status = updatedFlag ? "UPDATED" : (driftFlag ? "DRIFT_REJECTED" : "SKIPPED");
      return `<li>
        <div style="display:flex; gap:0.75rem; flex-wrap:wrap; align-items:baseline;">
          <span class="endpoint-chip"><code>${idx + 1}</code> ${escapeHtml(aid)}</span>
          <span class="endpoint-chip"><code>status</code> ${escapeHtml(status)}</span>
        </div>
        <div class="json-block" style="margin-top:0.5rem; max-height:160px; overflow:auto;">${escapeHtml(lesson.slice(0, 700))}${lesson.length > 700 ? "..." : ""}</div>
      </li>`;
    }).join("");

    return `
      <div class="output" style="margin-top:0; padding:1rem;">
        <div style="display:flex; gap:1rem; flex-wrap:wrap; margin-bottom:0.75rem;">
          <span class="endpoint-chip"><code>Agents</code> ${reports.length}</span>
          <span class="endpoint-chip"><code>Updated</code> ${updated}</span>
          <span class="endpoint-chip"><code>Drift Rejected</code> ${driftRejected}</span>
        </div>
        <ul style="list-style:none; padding-left:0; display:flex; flex-direction:column; gap:0.95rem;">
          ${lines || "<li>No reports found.</li>"}
        </ul>
      </div>
    `;
  }

  $("btn-view-scope-report")?.addEventListener("click", () => {
    if (!lastScopeMirror) {
      openAuxPanel("SCOPE Report", "<p>No SCOPE report available. Run the Director with SCOPE enabled.</p>");
      return;
    }
    openAuxPanel("SCOPE Report", renderScopeSummary(lastScopeMirror));
  });

  $("btn-view-evolution")?.addEventListener("click", () => {
    if (!lastScopeMirror) {
      openAuxPanel("DNA Evolution", "<p>No evolution data available.</p>");
      return;
    }
    openAuxPanel("DNA Evolution", renderEvolutionSummary(lastScopeMirror));
  });

  $("btn-dna").addEventListener("click", async () => {
    const aux = $("aux-panel");
    const content = $("aux-content");
    const title = $("aux-title");
    
    setLoading($("btn-dna"), true);
    title.textContent = "Agent DNA Vault";
    content.innerHTML = "<p style='text-align:center;'>Accessing DNA Vault...</p>";
    aux.hidden = false;

    try {
      const rows = await apiJson("/dna/agents");
      if (!rows || !rows.length) {
        content.innerHTML = "<p>Vault empty.</p>";
        return;
      }
      const html = `<table class="agents">
        <thead><tr><th>ID</th><th>Trait</th><th>XP</th><th>Ideology</th></tr></thead>
        <tbody>${rows.map(r => `<tr>
          <td><span style="color:var(--primary);">${escapeHtml(r.agent_id)}</span></td>
          <td>${escapeHtml(r.persona_trait)}</td>
          <td>${r.xp}</td>
          <td title="${escapeHtml(r.ideology)}">${escapeHtml(r.ideology.slice(0, 50))}...</td>
        </tr>`).join("")}</tbody>
      </table>`;
      content.innerHTML = html;
    } catch (e) {
      content.innerHTML = `<p class="status error">${e.message}</p>`;
    } finally {
      setLoading($("btn-dna"), false);
    }
  });

  $("btn-memory-add").addEventListener("click", async () => {
    const st = $("memory-status");
    const out = $("memory-output");
    const btn = $("btn-memory-add");

    const sessionId = $("session-id").value.trim();
    const agentId = $("memory-agent-id").value.trim();
    const phase = $("memory-phase").value.trim();
    const reasoning = $("memory-reasoning").value.trim();

    hide(out);
    if (!sessionId || !agentId || !reasoning) {
      show(st, "Session, Agent ID, and Reasoning are required.", "error");
      return;
    }

    setLoading(btn, true);
    try {
      await apiJson("/memory/reasoning", {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId,
          agent_id: agentId,
          reasoning,
          phase: phase || "user_input",
          metadata: { source: "ui" }
        }),
      });
      show(st, "Reasoning saved to memory.", "ok");
      $("memory-reasoning").value = "";
      refreshHistory();
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  $("btn-memory-retrieve").addEventListener("click", async () => {
    const st = $("memory-status");
    const out = $("memory-output");
    const btn = $("btn-memory-retrieve");

    const query = $("memory-retrieve-query").value.trim();
    const agentId = $("memory-retrieve-agent").value.trim();
    const topK = parseInt($("memory-retrieve-topk").value, 10) || 5;

    hide(out);
    if (!query) {
      show(st, "Query is required for retrieval.", "error");
      return;
    }

    setLoading(btn, true);
    try {
      const data = await apiJson("/memory/retrieve", {
        method: "POST",
        body: JSON.stringify({
          query,
          agent_id: agentId || null,
          phase: null,
          top_k: topK,
        }),
      });

      const results = data?.results || [];
      out.hidden = false;
      const items = (results || []).map((r, idx) => {
        const entry = r?.entry || {};
        const sim = typeof r?.similarity === "number" ? r.similarity : 0;
        const reasoning = (entry?.reasoning || "").slice(0, 260);
        const agent = entry?.agent_id || "unknown";
        const phase = entry?.phase || "unknown";
        return `<li>
          <div style="display:flex; gap:0.75rem; flex-wrap:wrap; align-items:baseline;">
            <span class="endpoint-chip"><code>#${idx + 1}</code> ${escapeHtml(agent)}</span>
            <span class="endpoint-chip"><code>phase</code> ${escapeHtml(phase)}</span>
            <span class="endpoint-chip"><code>sim</code> ${sim.toFixed(3)}</span>
          </div>
          <div class="json-block" style="margin-top:0.5rem; max-height:120px; overflow:auto;">${escapeHtml(reasoning)}${(entry?.reasoning || "").length > 260 ? "..." : ""}</div>
        </li>`;
      }).join("");

      out.innerHTML = `<h3>Retrieve Results</h3><ul style="list-style:none; padding-left:0; display:flex; flex-direction:column; gap:0.9rem;">
        ${items || "<li>No matches.</li>"}
      </ul>`;
      show(st, `Retrieved ${results.length} entr${results.length === 1 ? "y" : "ies"}.`, "ok");
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  $("btn-memory-vibes-get").addEventListener("click", async () => {
    const st = $("memory-status");
    const out = $("memory-output");
    const btn = $("btn-memory-vibes-get");

    const agentId = $("memory-vibes-agent").value.trim();
    hide(out);
    if (!agentId) {
      show(st, "Agent ID is required to fetch vibes.", "error");
      return;
    }

    setLoading(btn, true);
    try {
      const data = await apiJson(`/memory/vibes/${encodeURIComponent(agentId)}`);
      out.hidden = false;
      out.innerHTML = `<h3>Vibes</h3><pre class="json-block">${escapeHtml(JSON.stringify(data, null, 2))}</pre>`;
      show(st, "Vibes loaded.", "ok");
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading(btn, false);
    }
  });

  $("btn-council").addEventListener("click", async () => {
    const st = $("council-status");
    const out = $("council-output");
    hide(out);
    show(st, "Running Full Orchestrated Graph...", "pending");
    // Skill-Loom only UI: block the Council graph.
    show(st, "LangGraph Council mode is disabled. Use 'Run Skill-Loom'.", "error");
    return;
    setLoading($("btn-council"), true);
    try {
      const data = await apiJson("/council/run", {
        method: "POST",
        body: JSON.stringify({
          session_id: $("session-id").value,
          user_prompt: $("user-prompt").value,
          project_name: $("project-name").value,
          blueprint_version: parseInt($("blueprint-version").value, 10) || 1,
        }),
      });
      show(st, `Graph Complete. Phase: ${data.phase}`, data.error ? "error" : "ok");
      out.hidden = false;
      out.innerHTML = `<div class="json-block">${JSON.stringify(data, null, 2)}</div>`;
      if (data.blueprint) {
        lastBlueprint = data.blueprint;
        $("blueprint-chat-section").hidden = false;
      }
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading($("btn-council"), false);
    }
  });

  $("btn-skill-loom")?.addEventListener("click", async () => {
    const st = $("skill-loom-status");
    const out = $("skill-loom-output");
    // Reset any prior Arena/Council/Tier outputs so the user sees only Skill-Loom.
    hide($("tier1-status"));
    hide($("tier1-output"));
    hide($("tier2-status"));
    hide($("tier2-output"));
    hide($("director-status"));
    hide($("director-output"));
    hide($("council-status"));
    hide($("council-output"));

    hide(out);

    const sessionId = $("session-id").value.trim();
    const userPrompt = $("user-prompt").value.trim();
    const projectName = $("project-name").value.trim() || "skill_loom_project";
    const blueprintVersion = parseInt($("blueprint-version").value, 10) || 1;

    if (!sessionId || !userPrompt) {
      show(st, "Session ID and prompt are required.", "error");
      return;
    }

    show(st, "Running Skill-Loom (single thread)...", "pending");
    setLoading($("btn-skill-loom"), true);
    try {
      const data = await apiJson("/skill-loom/run", {
        method: "POST",
        body: JSON.stringify({
          session_id: sessionId,
          user_prompt: userPrompt,
          project_name: projectName,
          blueprint_version: blueprintVersion,
          mode: "full",
          // For this test we focus on SCOPE Mirror evolution.
          run_skill_optimization: false,
          run_scope_mirror: true,
        }),
      });

      show(st, "Skill-Loom complete.", "ok");
      out.hidden = false;
      out.innerHTML = `<div class="json-block">${escapeHtml(JSON.stringify(data, null, 2).slice(0, 4000))}${data.blueprint_markdown && data.blueprint_markdown.length > 4000 ? "..." : ""}</div>`;

      if (data.blueprint_markdown) {
        lastBlueprint = data.blueprint_markdown;
        $("blueprint-chat-section").hidden = false;
      }
      setActiveStep(4);
      refreshHistory();
    } catch (e) {
      show(st, e.message, "error");
    } finally {
      setLoading($("btn-skill-loom"), false);
    }
  });

  // New Feature Logic
  $("btn-redo-tier1").addEventListener("click", () => {
    $("btn-tier1").click();
  });

  async function openLog(type) {
    const sessionId = $("session-id").value.trim();
    if (!sessionId) return;
    
    const aux = $("aux-panel");
    const content = $("aux-content");
    const title = $("aux-title");

    title.textContent = `${type.toUpperCase()} Log Viewer`;
    content.innerHTML = "<p>Accessing logs...</p>";
    aux.hidden = false;

    try {
      const raw = await apiJson(`/logs/${type}/${sessionId}`);
      content.innerHTML = `<pre class="log-pre">${escapeHtml(raw)}</pre>`;
    } catch (e) {
      content.innerHTML = `<p class="status error">Error: ${escapeHtml(e.message)}</p>`;
    }
  }

  $("btn-view-tier1-log").addEventListener("click", () => openLog("tier1"));
  $("btn-view-tier2-log").addEventListener("click", () => openLog("tier2"));
  $("btn-close-aux").addEventListener("click", () => $("aux-panel").hidden = true);

  async function sendChat() {
    const input = $("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    
    const box = $("chat-messages");
    box.innerHTML += `<div class="msg user">${escapeHtml(msg)}</div>`;
    input.value = "";
    box.scrollTop = box.scrollHeight;

    const btn = $("btn-chat-send");
    setLoading(btn, true);
    try {
      const data = await apiJson("/blueprint/chat", {
        method: "POST",
        body: JSON.stringify({
          session_id: $("session-id").value,
          question: msg,
          project_name: $("project-name").value,
          blueprint_content: lastBlueprint || null
        })
      });
      // Handle cases where the backend returns an object instead of a string
      const ans = typeof data.answer === 'string' ? data.answer : JSON.stringify(data.answer, null, 2);
      box.innerHTML += `<div class="msg ai">${escapeHtml(ans)}</div>`;
      box.scrollTop = box.scrollHeight;
    } catch (e) {
      box.innerHTML += `<div class="msg ai error">Error: ${escapeHtml(e.message)}</div>`;
    } finally {
      setLoading(btn, false);
    }
  }

  $("btn-chat-send").addEventListener("click", sendChat);
  $("chat-input").addEventListener("keypress", (e) => {
    if (e.key === "Enter") sendChat();
  });

  async function refreshHistory() {
    const list = $("history-list");
    try {
      const history = await apiJson("/memory/build-history?limit=15");
      if (!history || !history.length) {
        list.innerHTML = '<li class="history-item empty">No sessions yet</li>';
        return;
      }
      
      const currentId = $("session-id").value;
      list.innerHTML = history.map(h => {
        const active = h.session_id === currentId ? 'active' : '';
        const phase = h.phase ? String(h.phase) : "session";
        // Restore agent-specific context if available
        let label = h.agent_id ? `${h.agent_id}: ${h.reasoning.slice(0, 15)}...` : `${phase}: ${String(h.session_id || "").slice(0, 8)}`;
        return `<li class="history-item ${active}" data-id="${h.session_id}">${escapeHtml(label)}</li>`;
      }).join("");

      document.querySelectorAll(".history-item").forEach(item => {
        item.addEventListener("click", () => {
          const id = item.dataset.id;
          if (!id) return;
          $("session-id").value = id;
          document.querySelectorAll(".history-item").forEach(i => i.classList.remove("active"));
          item.classList.add("active");
          // UI reset for new context
          lastGapCard = null;
          lastPauseId = null;
          lastBlueprint = "";
          lastScopeMirror = null;
          const box = $("chat-messages");
          if (box) box.innerHTML = "";
          hide($("tier1-output"));
          hide($("tier2-output"));
          hide($("director-status"));
          hide($("director-output"));
          const extra = $("director-extra-actions");
          if (extra) extra.hidden = true;
          hide($("blueprint-chat-section"));
          setActiveStep(1);
        });
      });
    } catch (e) {
      list.innerHTML = `<li class="history-item empty" style="color:var(--err);">Failed to load</li>`;
    }
  }

  if (!$("session-id").value) $("session-id").value = crypto.randomUUID();
  pingHealth();
  refreshHistory();
  setInterval(pingHealth, 30000);
  setInterval(refreshHistory, 60000); // Periodic sync
})();
