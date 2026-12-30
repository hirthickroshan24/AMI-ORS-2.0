// AMI-ORS 2.0 — Self-Contained SaaS Frontend Controller (XSS-Safe Markdown + Rich Citations)

function createChatSessionId() {
    return "session-" + (globalThis.crypto?.randomUUID?.() ||
        Date.now().toString(36) + "-" + Math.random().toString(36).slice(2));
}
let sessionId = createChatSessionId();
let chatRequestVersion = 0;
let chatPending = false;
const pendingSubmissions = new Map();
const nodesList = [
    "trigger_chat", "classify_enquiry", "edit_fields", "store_enquiry",
    "email_notification", "route_by_category", "generate_reply", "chat_reply"
];

const TAB_META = {
    chat: {
        title: "Live AI Agent",
        subtitle: "Gemini dynamic tool-calling support orchestrator"
    },
    escalations: {
        title: "Escalation Queue",
        subtitle: "Human-in-the-loop review, acknowledgement, and resolution"
    },
    enquiries: {
        title: "Stored Enquiries",
        subtitle: "Persistent SQLite ticket ledger and execution trace audit"
    },
    knowledge: {
        title: "Knowledge Base",
        subtitle: "PDF & text document extraction, chunking, and RAG indexing"
    },
    settings: {
        title: "Settings & Connections",
        subtitle: "Configure Google Gemini, offline mock mode, Pinecone, and email safety"
    }
};

function escapeHtml(value) {
    return String(value ?? "")
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

function formatInlineMarkdown(escapedLine) {
    // Runs ONLY on already-HTML-escaped text so XSS is impossible
    return escapedLine
        .replace(/`([^`]+)`/g, '<code class="md-code">$1</code>')
        .replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>")
        .replace(/(^|[^*])\*([^*]+)\*(?!\*)/g, "$1<em>$2</em>");
}

function renderSafeMarkdown(rawText) {
    const escaped = escapeHtml(rawText);
    const lines = escaped.split(/\r?\n/);
    const out = [];
    let listType = null; // "ul" | "ol"

    const closeList = () => {
        if (listType) {
            out.push(`</${listType}>`);
            listType = null;
        }
    };

    for (const line of lines) {
        const trimmed = line.trim();
        if (!trimmed) {
            closeList();
            out.push('<div style="height:6px;"></div>');
            continue;
        }

        const headingMatch = trimmed.match(/^#{1,3}\s+(.+)$/);
        if (headingMatch) {
            closeList();
            out.push(`<div class="md-heading">${formatInlineMarkdown(headingMatch[1])}</div>`);
            continue;
        }

        const ulMatch = trimmed.match(/^[-*]\s+(.+)$/);
        if (ulMatch) {
            if (listType !== "ul") {
                closeList();
                listType = "ul";
                out.push('<ul class="md-list">');
            }
            out.push(`<li>${formatInlineMarkdown(ulMatch[1])}</li>`);
            continue;
        }

        const olMatch = trimmed.match(/^\d+\.\s+(.+)$/);
        if (olMatch) {
            if (listType !== "ol") {
                closeList();
                listType = "ol";
                out.push('<ol class="md-list">');
            }
            out.push(`<li>${formatInlineMarkdown(olMatch[1])}</li>`);
            continue;
        }

        closeList();
        out.push(`<div>${formatInlineMarkdown(trimmed)}</div>`);
    }

    closeList();
    return out.join("");
}

document.addEventListener("DOMContentLoaded", () => {
    bindQuickQueries();
    refreshHealthBanner(false);
    refreshEscalationBadge();
    document.addEventListener("keydown", (e) => {
        if (e.key === "Escape") closeTraceModal();
    });
});

function toggleSidebar() {
    document.getElementById("sidebar").classList.toggle("open");
}

function providerDisplayName(meta) {
    return meta.provider_used === "openai" ? "OpenAI" : "Gemini";
}

function providerLiveTag(meta) {
    const used = providerDisplayName(meta).toUpperCase();
    if (meta.fallback_used) {
        const from = meta.primary_provider === "openai" ? "OPENAI" : "GEMINI";
        return `${used} LIVE (FALLBACK FROM ${from})`;
    }
    return `${used} LIVE`;
}

async function refreshHealthBanner(forceVerify = false) {
    const modePill = document.getElementById("header-mode-pill");
    const modeText = document.getElementById("header-mode-text");
    const emailPill = document.getElementById("header-email-pill");
    const sidebarModel = document.getElementById("sidebar-model");
    const sidebarEmail = document.getElementById("sidebar-email-mode");

    try {
        const res = await fetch(forceVerify ? "/api/health?verify=true" : "/api/health");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const h = await res.json();
        if (Number.isFinite(h.chat_timeout_ms) && h.chat_timeout_ms > 0) chatTimeoutMs = h.chat_timeout_ms;

        const usingOpenAI = h.llm_provider === "openai";
        const modelName = usingOpenAI ? (h.openai_model || "gpt-6.1-terra") : (h.gemini_model || "gemini-3.8-flash");
        const providerLabel = usingOpenAI ? "OpenAI" : "Gemini";
        if (sidebarModel) sidebarModel.textContent = modelName;
        if (sidebarEmail) sidebarEmail.textContent = (h.email_mode || "mock").toUpperCase();
        if (emailPill) emailPill.textContent = `Email: ${(h.email_mode || "mock").toUpperCase()}`;

        if (usingOpenAI) {
            if (h.openai_configured && !h.offline_mock_mode) {
                modePill.className = "status-pill is-live";
                modeText.textContent = `OpenAI configured • ${modelName}`;
                modePill.title = "OPENAI_API_KEY is configured. Use \"Test OpenAI\" in Settings to verify connectivity.";
            } else {
                modePill.className = "status-pill is-mock";
                modeText.textContent = `Offline Mock • ${modelName}`;
                modePill.title = "Running in Offline Mock Simulation mode, or OPENAI_API_KEY is not configured.";
            }
        } else if (h.gemini_connected && !h.offline_mock_mode) {
            modePill.className = "status-pill is-live";
            modeText.textContent = `Gemini Live • ${modelName}`;
            modePill.title = h.gemini_status_message || "Connected to Google Gemini";
        } else if (h.gemini_mode === "gemini_configured") {
            modePill.className = "status-pill is-info";
            modeText.textContent = `Gemini configured • ${modelName}`;
            modePill.title = h.gemini_status_message;
        } else {
            modePill.className = "status-pill is-mock";
            const reasonTag = h.gemini_mode === "gemini_error" ? "API Unavailable" : "Offline Mock";
            modeText.textContent = `${reasonTag} • ${modelName}`;
            modePill.title = h.gemini_status_message || "Running in Offline Mock Simulation mode";
        }
    } catch (err) {
        if (modePill && modeText) {
            modePill.className = "status-pill is-mock";
            modeText.textContent = "Status Check Failed";
            modePill.title = err.message;
        }
    }
}

// Retry only read requests when the browser cannot reach the server.
async function fetchDashboardResource(url) {
    const delays = [250, 750];
    for (let attempt = 0; ; attempt++) {
        try {
            return await fetch(url);
        } catch (err) {
            if (!(err instanceof TypeError)) throw err;
            if (attempt >= delays.length) {
                throw new Error("Cannot reach the application server. Check that it is running and refresh.");
            }
            await new Promise(resolve => setTimeout(resolve, delays[attempt]));
        }
    }
}

async function refreshEscalationBadge() {
    const badge = document.getElementById("escalation-count-badge");
    try {
        const res = await fetchDashboardResource("/api/escalations?status=Pending%20Review");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const list = await res.json();
        if (!Array.isArray(list)) throw new Error("Invalid escalation response");
        if (badge) {
            badge.textContent = String(list.length);
            badge.title = "Pending review";
        }
    } catch (err) {
        if (badge) {
            badge.textContent = "—";
            badge.title = `Escalation count unavailable: ${err.message}`;
        }
    }
}

function switchTab(tabId) {
    Object.keys(TAB_META).forEach(id => {
        const panel = document.getElementById("view-" + id);
        const btn = document.getElementById("tab-btn-" + id);
        if (panel) panel.classList.toggle("active", id === tabId);
        if (btn) btn.classList.toggle("active", id === tabId);
    });

    const meta = TAB_META[tabId] || TAB_META.chat;
    document.getElementById("topbar-heading").textContent = meta.title;
    document.getElementById("topbar-subheading").textContent = meta.subtitle;
    document.getElementById("sidebar").classList.remove("open");

    if (tabId === "escalations") loadEscalations();
    if (tabId === "enquiries") loadEnquiries();
    if (tabId === "knowledge") loadKBFiles();
    if (tabId === "settings") loadSettingsIntoForm();
}

function setSamplePrompt(type, focus = true) {
    const input = document.getElementById("chat-input");
    const prompts = {
        sales: "Show me your pricing plans.",
        support: "My dashboard is slow.",
        billing: "I was charged twice.",
        complaint: "I want to speak to a manager.",
        multi: "I cannot log in and I was charged twice."
    };
    if (!Object.hasOwn(prompts, type)) return false;
    input.value = prompts[type] || "";
    if (focus) input.focus();
    return true;
}

let quickQueriesBound = false;
function bindQuickQueries() {
    const container = document.getElementById("quick-queries");
    if (!container || quickQueriesBound) return;
    quickQueriesBound = true;
    container.addEventListener("click", event => {
        const button = event.target.closest("button[data-sample]");
        if (!button || !container.contains(button) || event.detail > 1 || chatPending) return;
        if (setSamplePrompt(button.dataset.sample, false)) {
            document.getElementById("chat-form").requestSubmit();
        }
    });
}

function setQuickQueriesDisabled(disabled) {
    const container = document.getElementById("quick-queries");
    if (container) container.querySelectorAll("button[data-sample]").forEach(button => { button.disabled = disabled; });
}

function startNewChat() {
    // Submitted requests may still finish on the server. Ignore their UI results.
    chatRequestVersion++;
    sessionId = createChatSessionId();
    chatPending = false;
    pendingSubmissions.clear();
    setQuickQueriesDisabled(false);
    document.getElementById("chat-messages").innerHTML = "";
    document.getElementById("chat-input").value = "";
    document.getElementById("chat-send-btn").disabled = false;
    document.getElementById("typing-indicator").hidden = true;
    document.getElementById("trace-enquiry-id").textContent = "READY";
    document.getElementById("trace-container").innerHTML =
        '<div class="empty-box">Send a message to view the agent execution timeline.</div>';
    document.getElementById("pipeline-status-text").textContent = "Ready to process customer enquiries";
    resetPipelineNodes();
    appendChatMessage("assistant", "AMI-ORS Support Agent", "Welcome to customer support. How can I help you today?");
    document.getElementById("chat-input").focus();
}

function validateCustomerDetails() {
    const name = document.getElementById("user-name");
    const email = document.getElementById("user-email");
    name.setCustomValidity(name.value.trim() ? "" : "Please enter a customer name.");
    if (!name.reportValidity()) return false;
    if (!email.reportValidity()) return false;
    return true;
}

function resetPipelineNodes() {
    nodesList.forEach(id => {
        const el = document.getElementById("node-" + id);
        const badge = document.getElementById("badge-" + id);
        if (el) el.className = "workflow-node";
        if (badge) badge.textContent = "WAITING";
    });
}

// Until health settings arrive, allow the maximum configured agent deadline plus recovery time.
let chatTimeoutMs = 210000;

async function handleChatSubmit(e) {
    e.preventDefault();
    if (chatPending) return;
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;
    if (!validateCustomerDetails()) return;

    const userName = document.getElementById("user-name").value.trim();
    const userEmail = document.getElementById("user-email").value.trim();
    const submissionKey = JSON.stringify([sessionId, userName, userEmail, msg]);
    const isRetry = pendingSubmissions.has(submissionKey);
    if (!isRetry) pendingSubmissions.set(submissionKey, createChatSessionId());
    const submissionId = pendingSubmissions.get(submissionKey);
    const requestVersion = ++chatRequestVersion;
    chatPending = true;

    if (!isRetry) appendChatMessage("user", userName, msg);
    input.value = "";

    resetPipelineNodes();
    const typingEl = document.getElementById("typing-indicator");
    const sendBtn = document.getElementById("chat-send-btn");
    typingEl.hidden = false;
    sendBtn.disabled = true;
    setQuickQueriesDisabled(true);
    document.getElementById("pipeline-status-text").textContent = "Agent evaluating tools & corporate policy...";
    document.getElementById("node-trigger_chat").classList.add("node-running");
    document.getElementById("badge-trigger_chat").textContent = "RUNNING";

    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), chatTimeoutMs);
    try {
        const response = await fetch("/api/chat", {
            method: "POST",
            signal: controller.signal,
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                  request_id: submissionId,
                message: msg,
                session_id: sessionId,
                user_name: userName,
                user_email: userEmail
            })
        });
        if (requestVersion !== chatRequestVersion) return;

        if (!response.ok) {
            let errMsg = `HTTP ${response.status}`;
            let recovery = null;
            try {
                const err = await response.json();
                errMsg = err.detail || err.message || errMsg;
                if (err.recoverable) recovery = err;
            } catch (_) {}
            throw Object.assign(new Error(errMsg), { recovery });
        }

        const data = await response.json();
        if (requestVersion !== chatRequestVersion) return;
          pendingSubmissions.delete(submissionKey);
        updatePipelineNodes(data.pipeline_trace || []);
        renderAgentTimeline(data.agent_steps || [], data.is_mock, data.execution_mode);

        const localGreeting = data.execution_mode === "local_greeting";
        const timeoutFallback = data.execution_mode === "local_timeout_fallback";
        const localFallback = data.execution_mode === "local_fallback";
        const actionConfirmation = data.execution_mode === "local_action_confirmation";
        const partialConfirmation = (actionConfirmation || localFallback) && (data.agent_steps || []).some(
            step => step.tool_name === "local_action_confirmation" && step.tool_output?.partial);
        document.getElementById("trace-enquiry-id").textContent = data.ticket_logged ? data.enquiry_id : localGreeting ? "DIRECT REPLY" : "DIRECT KB";
        const totalMs = (data.agent_steps || []).reduce((a, c) => a + (c.duration_ms || 0), 0).toFixed(0);
        const modeTag = partialConfirmation ? "PARTIAL ACTION CONFIRMATION" : localFallback ? "LOCAL FALLBACK" : actionConfirmation ? "CONFIRMED ACTIONS" : timeoutFallback ? "LOCAL TIMEOUT FALLBACK" : localGreeting ? "LOCAL GREETING" : data.is_mock ? "OFFLINE MOCK" : providerLiveTag(data);
        document.getElementById("pipeline-status-text").textContent =
            `${modeTag} • ${data.agent_steps.length} steps in ${totalMs}ms • ${data.routed_to}`;

        appendChatMessage(
            "assistant",
            partialConfirmation ? "Support Agent (Partial Action Confirmation)" : localFallback ? "Support Agent (Local Fallback)" : actionConfirmation ? "Support Agent (Action Confirmation)" : timeoutFallback ? "Support Agent (Local Timeout Fallback)" : localGreeting ? "Support Agent" : data.is_mock ? "Support Agent (Offline Mock)" : `${providerDisplayName(data)} Support Agent${data.fallback_used ? " (fallback)" : ""}`,
            data.reply,
            data
        );
        refreshEscalationBadge();
        refreshHealthBanner(false);
    } catch (err) {
        if (requestVersion !== chatRequestVersion) return;
        if (!input.value) input.value = msg;
        const recovery = err.recovery;
        const connectionLost = err.name === "AbortError" || err instanceof TypeError;
        if (recovery || connectionLost) {
            const state = recovery?.submission_state || "unknown";
            const reason = recovery?.reason === "timeout" || err.name === "AbortError" ? "The live service timed out." : "The request could not be completed.";
            const status = state === "not_saved" ? "No ticket was saved. You can retry this submission."
                : state === "saved" && recovery.ticket_id ? `Ticket ${recovery.ticket_id} was saved. Check Stored Enquiries for its current status.`
                : "Ticket status could not be confirmed. Check Stored Enquiries or retry this same submission.";
            const reference = recovery?.diagnostic_reference ? `\nDiagnostic reference ${recovery.diagnostic_reference}.` : "";
            const timeoutState = recovery?.reason === "timeout" || err.name === "AbortError";
            appendChatMessage("assistant", timeoutState ? "Recoverable Timeout" : "Recoverable Request", reason + " " + status + reference, { recovery: true });
            document.getElementById("pipeline-status-text").textContent = timeoutState ? "Recoverable timeout" : "Request awaiting retry or review";
        } else {
            appendChatMessage("assistant", "System Error", `Unable to process request: ${err.message}`);
            document.getElementById("pipeline-status-text").textContent = "Request failed";
        }
    } finally {
        clearTimeout(timeout);
        if (requestVersion === chatRequestVersion) {
            chatPending = false;
            typingEl.hidden = true;
            sendBtn.disabled = false;
            setQuickQueriesDisabled(false);
        }
    }
}

function updatePipelineNodes(traces) {
    traces.forEach(trace => {
        const nodeEl = document.getElementById("node-" + trace.node_id);
        const badgeEl = document.getElementById("badge-" + trace.node_id);
        if (nodeEl) {
            nodeEl.className = "workflow-node";
            if (trace.status === "success") nodeEl.classList.add("node-success");
            else if (trace.status === "warning" || trace.status === "mock") nodeEl.classList.add("node-warning");
            else if (trace.status === "skipped") nodeEl.classList.add("node-skipped");
            else nodeEl.classList.add("node-failed");
        }
        if (badgeEl) {
            badgeEl.textContent = trace.status === "skipped" ? "SKIPPED"
                : trace.status === "mock" ? "MOCK"
                : `${Math.round(trace.duration_ms || 0)}ms`;
        }
    });
}

function renderAgentTimeline(steps, isMock, executionMode) {
    document.getElementById("trace-container").innerHTML = renderStepsHtml(steps, isMock, executionMode);
}

function renderStepsHtml(steps, isMock, executionMode) {
    if (!steps || steps.length === 0) {
        return `<div class="empty-box">No tool executions recorded for this interaction.</div>`;
    }

    const banner = executionMode === "local_action_confirmation"
        ? `<div class="mode-banner is-mock"><strong>Local action confirmation:</strong> Saved actions were checked without another Gemini response.</div>`
        : executionMode === "local_fallback"
        ? `<div class="mode-banner is-mock"><strong>Local fallback:</strong> Local policy and knowledge tools handled a temporary live-service failure.</div>`
        : isMock
        ? `<div class="mode-banner is-mock"><strong>Offline Mock Simulation:</strong> Executed deterministic local simulation because live Gemini API is unavailable or mock mode is enabled.</div>`
        : `<div class="mode-banner is-live"><strong>Live Gemini Agent:</strong> Tools were selected dynamically via the <code>google-genai</code> SDK.</div>`;

    const cards = steps.map(step => {
        const statusClass =
            step.status === "success" ? "pill-teal"
            : step.status === "mock" || step.status === "warning" ? "pill-mock"
            : "pill-complaint";

        return `
            <div class="step-card">
                <div class="step-header">
                    <div class="step-tool">
                        <span class="step-num">#${escapeHtml(step.step_index)}</span>
                        <span>${escapeHtml(step.tool_name)}</span>
                    </div>
                    <div style="display:flex; align-items:center; gap:6px;">
                        <span class="pill ${statusClass}">${escapeHtml(String(step.status).toUpperCase())}</span>
                        <span class="mono" style="font-size:11px; color:var(--text-muted);">${Number(step.duration_ms || 0).toFixed(1)}ms</span>
                    </div>
                </div>
                <p class="step-summary">${escapeHtml(step.decision_summary)}</p>
                <details class="step-details">
                    <summary>Inspect tool inputs &amp; sanitized output</summary>
                    <div style="margin-top:6px;">
                        <div style="font-size:10.5px; font-weight:700; color:var(--text-muted); text-transform:uppercase;">Inputs</div>
                        <pre class="step-pre">${escapeHtml(JSON.stringify(step.tool_args, null, 2))}</pre>
                    </div>
                    <div style="margin-top:6px;">
                        <div style="font-size:10.5px; font-weight:700; color:var(--text-muted); text-transform:uppercase;">Sanitized Output</div>
                        <pre class="step-pre">${escapeHtml(JSON.stringify(step.tool_output, null, 2))}</pre>
                    </div>
                </details>
            </div>
        `;
    }).join("");

    return banner + cards;
}

function getCategoryPillClass(cat) {
    if (cat === "Sales") return "pill-sales";
    if (cat === "Support") return "pill-support";
    if (cat === "Billing") return "pill-billing";
    if (cat === "Complaint") return "pill-complaint";
    return "pill-other";
}

function appendChatMessage(role, sender, text, meta = null) {
    const messages = document.getElementById("chat-messages");
    const isUser = role === "user";

    const row = document.createElement("div");
    row.className = `chat-row ${isUser ? "is-user" : ""}`;

    let pillsHtml = "";
    let metaFactsHtml = "";
    let citationsHtml = "";

    if (meta && meta.category) {
        if (meta.ticket_logged) {
            pillsHtml += `<span class="pill ${getCategoryPillClass(meta.category)}">${escapeHtml(meta.category)}</span>`;
            if (meta.secondary_category) {
                pillsHtml += `<span class="pill pill-indigo">+${escapeHtml(meta.secondary_category)}</span>`;
            }
        } else {
            pillsHtml += `<span class="pill pill-indigo">Direct Answer</span>`;
        }
        if (meta.human_escalation_required) {
            pillsHtml += `<span class="pill pill-complaint">HITL Escalated</span>`;
        }
        const partial = ["local_action_confirmation", "local_fallback"].includes(meta.execution_mode) && (meta.agent_steps || []).some(
            step => step.tool_name === "local_action_confirmation" && step.tool_output?.partial);
        pillsHtml += meta.execution_mode === "local_action_confirmation"
            ? `<span class="pill pill-warning">${partial ? "Partial action confirmation" : "Confirmed actions"}</span>`
            : meta.execution_mode === "local_fallback"
            ? `<span class="pill pill-warning">${partial ? "Partial action confirmation" : "Local fallback"}</span>`
            : meta.execution_mode === "local_timeout_fallback"
            ? `<span class="pill pill-warning">Local timeout fallback</span>`
            : meta.execution_mode === "local_greeting"
            ? `<span class="pill pill-indigo">Local greeting</span>`
            : meta.is_mock
            ? `<span class="pill pill-mock">Mock Simulation</span>`
            : `<span class="pill pill-teal">${escapeHtml(providerLiveTag(meta))}</span>`;

        if (meta.ticket_logged) {
            metaFactsHtml = `
                <div class="meta-facts">
                    <div><strong>Ticket (SQLite):</strong> <span class="mono">${escapeHtml(meta.enquiry_id)}</span> • <strong>Priority:</strong> ${escapeHtml(meta.priority)} • <strong>Sentiment:</strong> ${escapeHtml(meta.sentiment)}</div>
                    <div><strong>Routing:</strong> ${escapeHtml(meta.routed_to)}</div>
                </div>
            `;
        }
    }

    if (meta && Array.isArray(meta.retrieved_sources)) {
        const validSources = meta.retrieved_sources.filter(s => Number(s.score || 0) > 0);
        if (validSources.length > 0) {
            citationsHtml = `
                <div class="citations-box">
                    <div style="font-weight:700; color:var(--indigo); margin-bottom:2px;">Knowledge Base Citations (${validSources.length}):</div>
                    ${validSources.map(s => {
                        const pageLabel = s.page ? ` • Page ${escapeHtml(s.page)}` : "";
                        const secLabel = s.section ? ` • ${escapeHtml(s.section)}` : "";
                        const excerpt = s.excerpt || (s.text ? s.text.slice(0, 200) : "");
                        return `
                            <div class="citation-item">
                                <div class="citation-header">
                                    <span>${escapeHtml(s.source)}${pageLabel}${secLabel}</span>
                                    <span class="mono" style="color:var(--teal);">Score: ${escapeHtml(s.score)}</span>
                                </div>
                                ${excerpt ? `<div class="citation-excerpt">${escapeHtml(excerpt)}</div>` : ""}
                            </div>
                        `;
                    }).join("")}
                </div>
            `;
        }
    }

    const renderedBody = isUser ? escapeHtml(text) : renderSafeMarkdown(text);

    row.innerHTML = `
        <div class="avatar ${isUser ? "is-user" : "is-agent"}">${isUser ? "U" : "AI"}</div>
        <div class="bubble ${isUser ? "is-user" : "is-agent"}">
            <div class="bubble-meta">
                <strong>${escapeHtml(sender)}</strong>
                <div style="display:flex; flex-wrap:wrap; gap:4px;">${pillsHtml}</div>
            </div>
            <div class="bubble-text">${renderedBody}</div>
            ${meta?.recovery ? '<button type="button" class="btn btn-secondary btn-sm" onclick="switchTab(\'enquiries\')">Open Stored Enquiries</button>' : ""}
            ${metaFactsHtml}
            ${citationsHtml}
        </div>
    `;

    messages.appendChild(row);
    messages.scrollTop = messages.scrollHeight;
}

async function loadEscalations() {
    const container = document.getElementById("escalations-list");
    const statusFilter = document.getElementById("escalation-filter-status").value;
    container.innerHTML = `<div class="empty-box"><span class="spinner"></span> Loading escalation queue...</div>`;

    try {
        const url = statusFilter ? `/api/escalations?status=${encodeURIComponent(statusFilter)}` : "/api/escalations";
        const res = await fetchDashboardResource(url);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const list = await res.json();
        refreshEscalationBadge();

        if (!list || list.length === 0) {
            container.innerHTML = `<div class="empty-box">No escalated tickets found for the selected filter.</div>`;
            return;
        }

        container.innerHTML = list.map(esc => {
            const badgeClass = esc.status === "Resolved" ? "pill-teal"
                : esc.status === "Acknowledged" ? "pill-support"
                : "pill-complaint";

            return `
                <div class="esc-card">
                    <div style="display:flex; flex-wrap:wrap; justify-content:space-between; gap:8px;">
                        <div style="display:flex; flex-wrap:wrap; align-items:center; gap:8px;">
                            <span class="mono" style="font-weight:700; color:var(--blue);">${escapeHtml(esc.enquiry_id)}</span>
                            <span class="pill ${badgeClass}">${escapeHtml(esc.status)}</span>
                            <span class="pill ${getCategoryPillClass(esc.category)}">${escapeHtml(esc.category)} • ${escapeHtml(esc.priority)}</span>
                        </div>
                        <span class="mono" style="font-size:11px; color:var(--text-muted);">${escapeHtml(esc.created_at)}</span>
                    </div>
                    <div style="font-size:12.5px;"><strong>Customer:</strong> ${escapeHtml(esc.user_name)} (${escapeHtml(esc.user_email)})</div>
                    <div style="font-size:12.5px; color:var(--amber);"><strong>Escalation Reason:</strong> ${escapeHtml(esc.reason)}</div>
                    ${esc.raw_message ? `<div style="padding:8px 10px; background:var(--card-subtle); border:1px solid var(--border-color); border-radius:8px; font-size:12.5px;">${escapeHtml(esc.raw_message)}</div>` : ""}
                    <div class="esc-actions">
                        <input id="notes-${escapeHtml(esc.enquiry_id)}" type="text" value="${escapeHtml(esc.reviewer_notes || "")}" placeholder="Reviewer notes..." class="input" style="flex:1; min-width:200px;">
                        <button type="button" onclick="updateEscalationStatus('${escapeHtml(esc.enquiry_id)}', 'Acknowledged')" class="btn btn-secondary btn-sm">Acknowledge</button>
                        <button type="button" onclick="updateEscalationStatus('${escapeHtml(esc.enquiry_id)}', 'Resolved')" class="btn btn-teal btn-sm">Mark Resolved</button>
                        <button type="button" onclick="viewStoredTrace('${escapeHtml(esc.enquiry_id)}')" class="btn btn-secondary btn-sm">View Trace</button>
                    </div>
                </div>
            `;
        }).join("");
    } catch (err) {
        container.innerHTML = `<div class="alert-banner alert-error">Failed to load escalations: ${escapeHtml(err.message)}</div>`;
    }
}

async function updateEscalationStatus(enquiryId, status) {
    const notesInput = document.getElementById("notes-" + enquiryId);
    const notes = notesInput ? notesInput.value : "";
    try {
        const res = await fetch(`/api/escalations/${encodeURIComponent(enquiryId)}`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ status, reviewer_notes: notes })
        });
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        loadEscalations();
    } catch (err) {
        alert("Failed to update escalation: " + err.message);
    }
}

let enquirySearchTimer = null;
let enquiryLoadVersion = 0;
function debouncedLoadEnquiries() {
    clearTimeout(enquirySearchTimer);
    // Invalidate in-flight results as soon as the input changes.
    enquiryLoadVersion++;
    if (!document.getElementById("enquiry-search-input").value.trim()) {
        loadEnquiries();
        return;
    }
    enquirySearchTimer = setTimeout(() => loadEnquiries(), 180);
}

async function loadEnquiries() {
    clearTimeout(enquirySearchTimer);
    const version = ++enquiryLoadVersion;
    const tbody = document.getElementById("enquiries-tbody");
    const cat = document.getElementById("enquiry-filter-category").value;
    const searchEl = document.getElementById("enquiry-search-input");
    const search = searchEl ? searchEl.value.trim() : "";
    tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:20px; color:var(--text-muted);"><span class="spinner"></span> Loading enquiries...</td></tr>`;

    try {
        const params = new URLSearchParams();
        if (cat) params.set("category", cat);
        if (search) params.set("search", search);
        const pageSize = 500;
        params.set("limit", String(pageSize));
        const list = [];
        while (true) {
            if (list.length) params.set("offset", String(list.length));
            const res = await fetchDashboardResource(`/api/enquiries?${params.toString()}`);
            if (!res.ok) throw new Error(`HTTP ${res.status}`);
            const page = await res.json();
            if (version !== enquiryLoadVersion) return;
            list.push(...page);
            if (page.length < pageSize) break;
        }

        if (!list || list.length === 0) {
            const emptyMsg = (cat || search)
                ? "No matching enquiries found."
                : "No enquiries stored yet. Send a message in Live AI Agent to create one.";
            tbody.innerHTML = `<tr><td colspan="8" style="text-align:center; padding:24px; color:var(--text-muted);">${emptyMsg}</td></tr>`;
            return;
        }

        tbody.innerHTML = list.map(e => {
            const modeBadge = e.execution_mode === "mock_simulation"
                ? `<span class="pill pill-mock">Mock</span>`
                : e.execution_mode === "local_fallback" ? `<span class="pill pill-warning">Local fallback</span>`
                : `<span class="pill pill-teal">Gemini</span>`;

            const secBadge = e.secondary_category
                ? ` <span class="pill pill-indigo">+${escapeHtml(e.secondary_category)}</span>`
                : "";

            return `
                <tr>
                    <td class="mono" style="font-weight:700; color:var(--blue); white-space:nowrap;">${escapeHtml(e.enquiry_id)}</td>
                    <td>
                        <div style="font-weight:600;">${escapeHtml(e.user_name)}</div>
                        <div style="font-size:11px; color:var(--text-muted);">${escapeHtml(e.user_email)}</div>
                    </td>
                    <td><span class="pill ${getCategoryPillClass(e.category)}">${escapeHtml(e.category)}</span>${secBadge}</td>
                    <td class="mono">${escapeHtml(e.priority)}</td>
                    <td>${escapeHtml(e.status || "Open")}</td>
                    <td>${modeBadge}</td>
                    <td class="msg-truncate" title="${escapeHtml(e.raw_message)}">${escapeHtml(e.raw_message)}</td>
                    <td><button type="button" onclick="viewStoredTrace('${escapeHtml(e.enquiry_id)}')" class="btn btn-secondary btn-sm">Trace</button></td>
                </tr>
            `;
        }).join("");
    } catch (err) {
        if (version !== enquiryLoadVersion) return;
        tbody.innerHTML = `<tr><td colspan="8" style="padding:16px; color:var(--rose);">Failed to load enquiries: ${escapeHtml(err.message)}</td></tr>`;
    }
}

async function viewStoredTrace(enquiryId) {
    const modal = document.getElementById("trace-modal");
    const title = document.getElementById("trace-modal-title");
    const body = document.getElementById("trace-modal-body");

    title.textContent = `Stored Agent Trace — ${enquiryId}`;
    body.innerHTML = `<div class="empty-box"><span class="spinner"></span> Loading stored agent trace...</div>`;
    modal.hidden = false;

    try {
        const res = await fetchDashboardResource(`/api/enquiries/${encodeURIComponent(enquiryId)}/traces`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();
        const isMock = data.enquiry && data.enquiry.execution_mode === "mock_simulation";
        body.innerHTML = renderStepsHtml(data.agent_steps || [], isMock, data.enquiry?.execution_mode);
    } catch (err) {
        body.innerHTML = `<div class="alert-banner alert-error">Error loading trace: ${escapeHtml(err.message)}</div>`;
    }
}

function closeTraceModal() {
    document.getElementById("trace-modal").hidden = true;
}

function handleModalBackdropClick(e) {
    if (e.target && e.target.id === "trace-modal") {
        closeTraceModal();
    }
}

async function loadKBFiles() {
    const container = document.getElementById("kb-files-list");
    container.innerHTML = `<div class="empty-box"><span class="spinner"></span> Loading KB files...</div>`;

    try {
        const res = await fetch("/api/kb/files");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const files = await res.json();

        if (!files || files.length === 0) {
            container.innerHTML = `<div class="empty-box">No knowledge base files found.</div>`;
            return;
        }
        container.innerHTML = files.map(f => `
            <div class="kb-file-card">
                <span class="mono" style="font-size:12px; font-weight:600; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(f.name)}</span>
                <span class="pill pill-other mono">${(f.size_bytes / 1024).toFixed(1)} KB</span>
            </div>
        `).join("");
    } catch (err) {
        container.innerHTML = `<div class="alert-banner alert-error">Failed to load files: ${escapeHtml(err.message)}</div>`;
    }
}

async function uploadKBFile() {
    const fileInput = document.getElementById("kb-file-input");
    if (!fileInput.files || fileInput.files.length === 0) {
        showIngestResult("Please select a file before indexing.", true);
        return;
    }
    const formData = new FormData();
    formData.append("file", fileInput.files[0]);

    const btn = document.getElementById("kb-upload-btn");
    btn.disabled = true;
    btn.textContent = "Indexing...";

    try {
        const res = await fetch("/api/ingest", { method: "POST", body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Ingestion failed");
        showIngestResult(`${data.file_name} • ${data.chunks_indexed} chunks in ${data.duration_ms}ms — ${data.message}`, false);
        loadKBFiles();
    } catch (e) {
        showIngestResult(e.message, true);
    } finally {
        btn.disabled = false;
        btn.textContent = "Extract, Chunk & Index";
    }
}

async function ingestGDriveFile() {
    const fileId = document.getElementById("kb-gdrive-input").value.trim();
    if (!fileId) {
        showIngestResult("Please enter a Google Drive File ID.", true);
        return;
    }
    const formData = new FormData();
    formData.append("google_drive_file_id", fileId);

    const btn = document.getElementById("kb-gdrive-btn");
    btn.disabled = true;
    btn.textContent = "Downloading & Indexing...";

    try {
        const res = await fetch("/api/ingest", { method: "POST", body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Google Drive ingestion failed");
        showIngestResult(`${data.file_name} • ${data.chunks_indexed} chunks — ${data.message}`, false);
        loadKBFiles();
    } catch (e) {
        showIngestResult(e.message, true);
    } finally {
        btn.disabled = false;
        btn.textContent = "Download & Index";
    }
}

function showIngestResult(message, isError) {
    const box = document.getElementById("ingestion-result-box");
    box.hidden = false;
    box.className = `alert-banner ${isError ? "alert-error" : "alert-success"}`;
    box.textContent = message;
}

async function loadSettingsIntoForm() {
    try {
        const res = await fetch("/api/settings");
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const data = await res.json();

        document.getElementById("cfg-llm-provider").value = data.LLM_PROVIDER || "gemini";
        document.getElementById("cfg-ai-fallback").value = data.AI_FALLBACK_ENABLED ? "True" : "False";
        document.getElementById("cfg-gemini-model").value = data.GEMINI_MODEL || "gemini-3.8-flash";
        document.getElementById("cfg-offline-mock").value = data.OFFLINE_MOCK_MODE ? "True" : "False";
        document.getElementById("cfg-gemini-key-status").textContent = data.GEMINI_API_KEY_SET ? "(Key Configured)" : "(Not Set)";
        document.getElementById("cfg-openai-model").value = data.OPENAI_MODEL || "gpt-6.1-terra";
        document.getElementById("cfg-openai-key-status").textContent = data.OPENAI_API_KEY_SET ? "(Key Configured)" : "(Not Set)";
        document.getElementById("cfg-pinecone-key-status").textContent = data.PINECONE_API_KEY_SET ? "(Key Configured)" : "(Not Set)";
        document.getElementById("cfg-pinecone-index").value = data.PINECONE_INDEX_NAME || "customer-support-kb";
        document.getElementById("cfg-email-mode").value = data.EMAIL_MODE || "mock";
        document.getElementById("cfg-smtp-user").value = data.SMTP_USER || "";
        document.getElementById("cfg-sales-email").value = data.SALES_EMAIL || "";
        document.getElementById("cfg-support-email").value = data.SUPPORT_EMAIL || "";
        document.getElementById("cfg-complaint-email").value = data.COMPLAINT_EMAIL || "";
        document.getElementById("cfg-billing-email").value = data.BILLING_EMAIL || "";
        document.getElementById("cfg-sheet-id").value = data.GOOGLE_SHEET_ID || "";
    } catch (e) {
        showSettingsStatus("Failed to load settings: " + e.message, true);
    }
}

async function saveSettings() {
    const payload = {
        settings: {
            LLM_PROVIDER: document.getElementById("cfg-llm-provider").value,
            AI_FALLBACK_ENABLED: document.getElementById("cfg-ai-fallback").value,
            GEMINI_MODEL: document.getElementById("cfg-gemini-model").value.trim() || "gemini-3.8-flash",
            OPENAI_MODEL: document.getElementById("cfg-openai-model").value.trim() || "gpt-6.1-terra",
            OFFLINE_MOCK_MODE: document.getElementById("cfg-offline-mock").value,
            PINECONE_INDEX_NAME: document.getElementById("cfg-pinecone-index").value.trim(),
            EMAIL_MODE: document.getElementById("cfg-email-mode").value,
            SMTP_USER: document.getElementById("cfg-smtp-user").value.trim(),
            SALES_EMAIL: document.getElementById("cfg-sales-email").value.trim(),
            SUPPORT_EMAIL: document.getElementById("cfg-support-email").value.trim(),
            COMPLAINT_EMAIL: document.getElementById("cfg-complaint-email").value.trim(),
            BILLING_EMAIL: document.getElementById("cfg-billing-email").value.trim(),
            GOOGLE_SHEET_ID: document.getElementById("cfg-sheet-id").value.trim()
        }
    };

    const geminiKey = document.getElementById("cfg-gemini-key").value.trim();
    if (geminiKey) payload.settings.GEMINI_API_KEY = geminiKey;

    const openaiKey = document.getElementById("cfg-openai-key").value.trim();
    if (openaiKey) payload.settings.OPENAI_API_KEY = openaiKey;

    const pineconeKey = document.getElementById("cfg-pinecone-key").value.trim();
    if (pineconeKey) payload.settings.PINECONE_API_KEY = pineconeKey;

    try {
        const res = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const msg = await res.json();
        if (!res.ok) throw new Error(msg.detail || "Failed to save settings");
        showSettingsStatus(msg.message + " Re-verifying status...", false);
        document.getElementById("cfg-gemini-key").value = "";
        document.getElementById("cfg-pinecone-key").value = "";
        await refreshHealthBanner(true);
        await loadSettingsIntoForm();
    } catch (e) {
        showSettingsStatus("Save failed: " + e.message, true);
    }
}

function showSettingsStatus(message, isError) {
    const el = document.getElementById("settings-status-msg");
    el.hidden = false;
    el.className = `alert-banner ${isError ? "alert-error" : "alert-success"}`;
    el.textContent = message;
}

async function testConnection(service, btnEl) {
    const banner = document.getElementById("connection-test-banner");
    const origText = btnEl ? btnEl.textContent : "";
    if (btnEl) {
        btnEl.disabled = true;
        btnEl.textContent = "Testing...";
    }
    try {
        const res = await fetch("/api/settings/test-connection", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ service })
        });
        const data = await res.json();
        if (banner) {
            banner.hidden = false;
            banner.className = `alert-banner ${data.connected ? "alert-success" : "alert-error"}`;
            banner.textContent = `${data.service}: ${data.connected ? "SUCCESS" : "FAILED"} — ${data.message}`;
        }
        showSettingsStatus(`${data.service}: ${data.message}`, !data.connected);
        if (service === "llm") refreshHealthBanner(false);
    } catch (e) {
        showSettingsStatus("Connection test error: " + e.message, true);
    } finally {
        if (btnEl) {
            btnEl.disabled = false;
            btnEl.textContent = origText;
        }
    }
}
