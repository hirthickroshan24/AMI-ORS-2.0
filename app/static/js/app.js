// AMI-ORS 2.0 - Client JS (XSS-safe DOM rendering + Agent Execution Timeline + Escalation Queue)

const sessionId = "session-" + Math.random().toString(36).substring(2, 9);
const nodesList = [
    "trigger_chat", "classify_enquiry", "edit_fields", "store_enquiry",
    "email_notification", "route_by_category", "generate_reply", "chat_reply"
];

function escapeHtml(value) {
    const str = String(value ?? "");
    return str
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;")
        .replace(/'/g, "&#39;");
}

document.addEventListener("DOMContentLoaded", () => {
    refreshHealthBanner();
    refreshEscalationBadge();
});

async function refreshHealthBanner() {
    try {
        const res = await fetch("/api/health");
        const h = await res.json();
        const modePill = document.getElementById("header-mode-pill");
        const emailPill = document.getElementById("header-email-pill");
        if (h.live_gemini_configured && !h.offline_mock_mode) {
            modePill.textContent = `Gemini Live (${h.gemini_model})`;
            modePill.className = "px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-500/20 text-emerald-300 border border-emerald-500/30";
        } else {
            modePill.textContent = "Offline Mock Simulation";
            modePill.className = "px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/30";
        }
        emailPill.textContent = `Email: ${(h.email_mode || "mock").toUpperCase()}`;
    } catch (_) {}
}

async function refreshEscalationBadge() {
    try {
        const res = await fetch("/api/escalations?status=Pending%20Review");
        const list = await res.json();
        const badge = document.getElementById("escalation-count-badge");
        if (badge) badge.textContent = Array.isArray(list) ? String(list.length) : "0";
    } catch (_) {}
}

function switchTab(tabId) {
    const views = ["chat", "escalations", "enquiries", "knowledge"];
    views.forEach(v => {
        document.getElementById("view-" + v).classList.add("hidden");
        const btn = document.getElementById("tab-btn-" + v);
        if (btn) {
            btn.className = "px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium text-slate-300 hover:bg-slate-800 transition flex items-center gap-1.5";
        }
    });

    document.getElementById("view-" + tabId).classList.remove("hidden");
    const activeBtn = document.getElementById("tab-btn-" + tabId);
    if (activeBtn) {
        activeBtn.className = "px-3 py-1.5 rounded-lg text-xs sm:text-sm font-medium bg-blue-600 text-white shadow-sm transition flex items-center gap-1.5";
    }

    if (tabId === "escalations") loadEscalations();
    if (tabId === "enquiries") loadEnquiries();
    if (tabId === "knowledge") loadKBFiles();
}

function setSamplePrompt(type) {
    const input = document.getElementById("chat-input");
    const prompts = {
        sales: "Hi, we are looking to upgrade to the Enterprise plan for 75 team members. What is your custom pricing and SLA?",
        support: "Hello, my team is getting an authentication timeout error when configuring our API key. How do we resolve this?",
        billing: "Could you send a copy of our latest tax invoice and verify a double charge on our subscription?",
        complaint: "This service has been failing all morning and my previous ticket was ignored. I want to speak to a manager immediately!",
        multi: "The product I purchased arrived damaged and I am very unhappy with the delay. I want a full refund and technical help."
    };
    input.value = prompts[type] || "";
    input.focus();
}

function resetPipelineNodes() {
    nodesList.forEach(id => {
        const el = document.getElementById("node-" + id);
        const badge = document.getElementById("badge-" + id);
        if (el) el.className = "workflow-node";
        if (badge) {
            badge.textContent = "WAITING";
            badge.className = "node-badge";
        }
    });
}

async function handleChatSubmit(e) {
    e.preventDefault();
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;

    const userName = document.getElementById("user-name").value.trim() || "Alex Rivera";
    const userEmail = document.getElementById("user-email").value.trim() || "alex.rivera@example.com";

    appendChatMessage("user", userName, msg);
    input.value = "";

    resetPipelineNodes();
    document.getElementById("typing-indicator").classList.remove("hidden");
    document.getElementById("pipeline-status-text").textContent = "Agent evaluating tools & policy...";
    document.getElementById("chat-send-btn").disabled = true;
    document.getElementById("node-trigger_chat").classList.add("node-running");
    document.getElementById("badge-trigger_chat").textContent = "RUNNING";

    try {
        const response = await fetch("/api/chat", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                message: msg,
                session_id: sessionId,
                user_name: userName,
                user_email: userEmail
            })
        });

        if (!response.ok) {
            let errMsg = "Error processing chat";
            try {
                const err = await response.json();
                errMsg = err.detail || err.message || JSON.stringify(err);
            } catch (_) {
                errMsg = await response.text();
            }
            throw new Error(errMsg);
        }

        const data = await response.json();
        updatePipelineNodes(data.pipeline_trace || []);
        renderAgentTimeline(data.agent_steps || [], data.is_mock);

        document.getElementById("trace-enquiry-id").textContent = data.enquiry_id;
        const totalMs = (data.agent_steps || []).reduce((a, c) => a + (c.duration_ms || 0), 0).toFixed(0);
        const modeTag = data.is_mock ? "OFFLINE MOCK" : "GEMINI AGENT";
        document.getElementById("pipeline-status-text").textContent =
            `${modeTag} • ${data.agent_steps.length} steps in ${totalMs}ms • Routed: ${data.routed_to}`;

        appendChatMessage("assistant", data.is_mock ? "Support Agent (Mock Simulation)" : "Gemini Support Agent", data.reply, data);
        refreshEscalationBadge();
    } catch (err) {
        appendChatMessage("assistant", "System", `Error: ${err.message}`);
        document.getElementById("pipeline-status-text").textContent = "Workflow error";
    } finally {
        document.getElementById("typing-indicator").classList.add("hidden");
        document.getElementById("chat-send-btn").disabled = false;
    }
}

function updatePipelineNodes(traces) {
    traces.forEach(trace => {
        const nodeEl = document.getElementById("node-" + trace.node_id);
        const badgeEl = document.getElementById("badge-" + trace.node_id);
        if (nodeEl) {
            nodeEl.classList.remove("node-running");
            if (trace.status === "success") nodeEl.classList.add("node-success");
            else if (trace.status === "warning" || trace.status === "mock") nodeEl.classList.add("node-warning");
            else if (trace.status === "skipped") nodeEl.classList.add("opacity-60");
            else nodeEl.classList.add("node-failed");
        }
        if (badgeEl) {
            badgeEl.textContent = trace.status === "skipped" ? "SKIPPED" : trace.status === "mock" ? "MOCK" : `${Math.round(trace.duration_ms)}ms`;
        }
    });
}

function renderAgentTimeline(steps, isMock) {
    const container = document.getElementById("trace-container");
    container.innerHTML = renderStepsHtml(steps, isMock);
}

function renderStepsHtml(steps, isMock) {
    if (!steps || steps.length === 0) {
        return `<div class="text-slate-500 italic p-4 text-center">No agent tool executions recorded.</div>`;
    }
    const banner = isMock
        ? `<div class="p-2.5 rounded-lg bg-amber-500/15 border border-amber-500/30 text-amber-300 text-[11px] flex items-center gap-2">
                <i class="fa-solid fa-flask"></i>
                <span><strong>Offline Mock Simulation:</strong> Simulated agent execution (live Gemini API unavailable or mock mode enabled).</span>
           </div>`
        : `<div class="p-2.5 rounded-lg bg-emerald-500/15 border border-emerald-500/30 text-emerald-300 text-[11px] flex items-center gap-2">
                <i class="fa-solid fa-microchip"></i>
                <span><strong>Live Gemini Agent:</strong> Dynamic tool selection executed via <code>google-genai</code>.</span>
           </div>`;

    const cards = steps.map(step => {
        const statusColor =
            step.status === "success" ? "text-emerald-400 border-emerald-500/30 bg-emerald-500/10"
            : step.status === "mock" ? "text-amber-300 border-amber-500/30 bg-amber-500/10"
            : step.status === "warning" ? "text-amber-400 border-amber-500/30 bg-amber-500/10"
            : "text-rose-400 border-rose-500/30 bg-rose-500/10";

        return `
            <div class="bg-slate-950/90 border border-slate-800 rounded-xl p-3 space-y-2">
                <div class="flex items-center justify-between gap-2">
                    <div class="flex items-center gap-2">
                        <span class="px-1.5 py-0.5 rounded bg-slate-800 text-slate-300 font-mono text-[10px]">#${escapeHtml(step.step_index)}</span>
                        <span class="font-semibold text-cyan-300 font-mono">${escapeHtml(step.tool_name)}</span>
                    </div>
                    <div class="flex items-center gap-2">
                        <span class="px-2 py-0.5 rounded-full text-[10px] font-semibold border ${statusColor}">${escapeHtml(step.status.toUpperCase())}</span>
                        <span class="text-[10px] text-slate-500 font-mono">${Number(step.duration_ms || 0).toFixed(1)}ms</span>
                    </div>
                </div>
                <p class="text-slate-200 text-[11px] leading-snug">${escapeHtml(step.decision_summary)}</p>
                <details class="text-[10px] text-slate-400">
                    <summary class="cursor-pointer hover:text-slate-200 select-none">Inspect tool inputs &amp; sanitized output</summary>
                    <div class="mt-1.5 space-y-1.5">
                        <div>
                            <div class="text-slate-500 uppercase font-semibold mb-0.5">Inputs</div>
                            <pre class="bg-slate-900 p-2 rounded border border-slate-800 overflow-x-auto text-slate-300">${escapeHtml(JSON.stringify(step.tool_args, null, 2))}</pre>
                        </div>
                        <div>
                            <div class="text-slate-500 uppercase font-semibold mb-0.5">Sanitized Output</div>
                            <pre class="bg-slate-900 p-2 rounded border border-slate-800 overflow-x-auto text-slate-300">${escapeHtml(JSON.stringify(step.tool_output, null, 2))}</pre>
                        </div>
                    </div>
                </details>
            </div>
        `;
    }).join("");

    return banner + cards;
}

function appendChatMessage(role, sender, text, meta = null) {
    const messages = document.getElementById("chat-messages");
    const isUser = role === "user";

    const bubble = document.createElement("div");
    bubble.className = `flex items-start space-x-3 ${isUser ? "flex-row-reverse space-x-reverse" : ""}`;

    let pillsHtml = "";
    if (meta && meta.category) {
        let color = "bg-slate-700 text-slate-300";
        if (meta.category === "Sales") color = "bg-emerald-500/20 text-emerald-300 border border-emerald-500/30";
        if (meta.category === "Support") color = "bg-sky-500/20 text-sky-300 border border-sky-500/30";
        if (meta.category === "Billing") color = "bg-amber-500/20 text-amber-300 border border-amber-500/30";
        if (meta.category === "Complaint") color = "bg-rose-500/20 text-rose-300 border border-rose-500/30";
        pillsHtml += `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold ${color}">${escapeHtml(meta.category)}</span>`;
        if (meta.secondary_category) {
            pillsHtml += `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-purple-500/20 text-purple-300 border border-purple-500/30">+${escapeHtml(meta.secondary_category)}</span>`;
        }
        if (meta.human_escalation_required) {
            pillsHtml += `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-rose-600/30 text-rose-200 border border-rose-500/50">HITL Escalated</span>`;
        }
        if (meta.is_mock) {
            pillsHtml += `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-amber-500/20 text-amber-300 border border-amber-500/30">Mock</span>`;
        }
    }

    let citationsHtml = "";
    if (meta && meta.retrieved_sources && meta.retrieved_sources.length > 0) {
        citationsHtml = `
            <div class="mt-2.5 pt-2 border-t border-slate-700/70 text-[11px] text-slate-400">
                <div class="font-semibold text-cyan-400 mb-1"><i class="fa-solid fa-book-open mr-1"></i>Knowledge Base Citations:</div>
                <div class="space-y-1">
                    ${meta.retrieved_sources.map(s => `<div class="bg-slate-950/70 p-1.5 rounded border border-slate-800 font-mono text-[10px]">${escapeHtml(s.source)} (score: ${escapeHtml(s.score)})</div>`).join("")}
                </div>
            </div>
        `;
    }

    bubble.innerHTML = `
        <div class="w-8 h-8 rounded-full ${isUser ? "bg-blue-600 text-white" : "bg-indigo-600/30 border border-indigo-500/40 text-indigo-300"} flex items-center justify-center text-xs shrink-0 font-bold">
            ${isUser ? '<i class="fa-solid fa-user"></i>' : '<i class="fa-solid fa-robot"></i>'}
        </div>
        <div class="${isUser ? "bg-blue-600 text-white rounded-tr-none" : "bg-slate-800/80 border border-slate-700/70 text-slate-200 rounded-tl-none"} rounded-2xl p-3.5 max-w-[85%] text-sm shadow-md">
            <div class="flex flex-wrap items-center justify-between gap-2 text-xs mb-1.5 opacity-90">
                <span class="font-semibold">${escapeHtml(sender)}</span>
                <div class="flex flex-wrap gap-1">${pillsHtml}</div>
            </div>
            <div class="whitespace-pre-wrap leading-relaxed">${escapeHtml(text)}</div>
            ${citationsHtml}
        </div>
    `;

    messages.appendChild(bubble);
    messages.scrollTop = messages.scrollHeight;
}

async function loadEscalations() {
    const container = document.getElementById("escalations-list");
    const statusFilter = document.getElementById("escalation-filter-status").value;
    container.innerHTML = `<div class="text-slate-500 text-xs text-center p-6">Loading escalations...</div>`;

    try {
        const url = statusFilter ? `/api/escalations?status=${encodeURIComponent(statusFilter)}` : "/api/escalations";
        const res = await fetch(url);
        const list = await res.json();
        refreshEscalationBadge();

        if (!list || list.length === 0) {
            container.innerHTML = `<div class="text-slate-500 text-xs text-center p-8 border border-dashed border-slate-800 rounded-xl">No escalated tickets match this filter.</div>`;
            return;
        }

        container.innerHTML = list.map(esc => {
            const badgeClass =
                esc.status === "Resolved" ? "bg-emerald-500/20 text-emerald-300 border-emerald-500/30"
                : esc.status === "Acknowledged" ? "bg-sky-500/20 text-sky-300 border-sky-500/30"
                : "bg-rose-500/20 text-rose-300 border-rose-500/30";

            return `
                <div class="bg-slate-950/80 border border-slate-800 rounded-xl p-4 space-y-2.5 text-xs">
                    <div class="flex flex-wrap items-center justify-between gap-2">
                        <div class="flex flex-wrap items-center gap-2">
                            <span class="font-mono font-bold text-blue-400">${escapeHtml(esc.enquiry_id)}</span>
                            <span class="px-2 py-0.5 rounded-full border text-[10px] font-semibold ${badgeClass}">${escapeHtml(esc.status)}</span>
                            <span class="px-2 py-0.5 rounded bg-slate-800 text-slate-300 text-[10px]">${escapeHtml(esc.category)} • ${escapeHtml(esc.priority)}</span>
                        </div>
                        <span class="text-[10px] text-slate-500">${escapeHtml(esc.created_at)}</span>
                    </div>
                    <div class="text-slate-300"><strong>Customer:</strong> ${escapeHtml(esc.user_name)} (${escapeHtml(esc.user_email)})</div>
                    <div class="text-amber-300"><strong>Escalation Reason:</strong> ${escapeHtml(esc.reason)}</div>
                    ${esc.raw_message ? `<div class="bg-slate-900 p-2.5 rounded border border-slate-800 text-slate-300">${escapeHtml(esc.raw_message)}</div>` : ""}
                    <div class="flex flex-wrap items-center gap-2 pt-1">
                        <input id="notes-${escapeHtml(esc.enquiry_id)}" type="text" value="${escapeHtml(esc.reviewer_notes || "")}" placeholder="Add reviewer notes..."
                            class="flex-1 min-w-[200px] bg-slate-900 border border-slate-700 rounded-lg px-3 py-1.5 text-xs text-slate-200">
                        <button onclick="updateEscalationStatus('${escapeHtml(esc.enquiry_id)}', 'Acknowledged')" class="px-3 py-1.5 bg-sky-600/80 hover:bg-sky-600 text-white rounded-lg font-semibold">Acknowledge</button>
                        <button onclick="updateEscalationStatus('${escapeHtml(esc.enquiry_id)}', 'Resolved')" class="px-3 py-1.5 bg-emerald-600/80 hover:bg-emerald-600 text-white rounded-lg font-semibold">Mark Resolved</button>
                        <button onclick="viewStoredTrace('${escapeHtml(esc.enquiry_id)}')" class="px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-slate-200 rounded-lg border border-slate-700">View Trace</button>
                    </div>
                </div>
            `;
        }).join("");
    } catch (err) {
        container.innerHTML = `<div class="text-rose-400 text-xs p-4">Failed to load escalations: ${escapeHtml(err.message)}</div>`;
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
        if (!res.ok) throw new Error("Failed to update escalation");
        loadEscalations();
    } catch (err) {
        alert("Error: " + err.message);
    }
}

async function loadEnquiries() {
    const tbody = document.getElementById("enquiries-tbody");
    const cat = document.getElementById("enquiry-filter-category").value;
    tbody.innerHTML = `<tr><td colspan="8" class="p-4 text-center text-slate-500">Loading...</td></tr>`;

    try {
        const url = cat ? `/api/enquiries?category=${encodeURIComponent(cat)}` : "/api/enquiries";
        const res = await fetch(url);
        const list = await res.json();
        if (!list || list.length === 0) {
            tbody.innerHTML = `<tr><td colspan="8" class="p-6 text-center text-slate-500">No enquiries stored yet.</td></tr>`;
            return;
        }

        tbody.innerHTML = list.map(e => {
            let catColor = "bg-slate-800 text-slate-300";
            if (e.category === "Sales") catColor = "bg-emerald-500/20 text-emerald-300";
            if (e.category === "Support") catColor = "bg-sky-500/20 text-sky-300";
            if (e.category === "Billing") catColor = "bg-amber-500/20 text-amber-300";
            if (e.category === "Complaint") catColor = "bg-rose-500/20 text-rose-300";

            const modeBadge = e.execution_mode === "mock_simulation"
                ? `<span class="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-300 text-[10px]">Mock</span>`
                : `<span class="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-300 text-[10px]">Gemini</span>`;

            return `
                <tr class="hover:bg-slate-900/60 transition">
                    <td class="p-3 font-mono font-bold text-blue-400 whitespace-nowrap">${escapeHtml(e.enquiry_id)}</td>
                    <td class="p-3">
                        <div class="font-medium text-slate-100">${escapeHtml(e.user_name)}</div>
                        <div class="text-[10px] text-slate-400">${escapeHtml(e.user_email)}</div>
                    </td>
                    <td class="p-3"><span class="px-2 py-0.5 rounded text-[10px] font-semibold ${catColor}">${escapeHtml(e.category)}</span></td>
                    <td class="p-3 font-mono">${escapeHtml(e.priority)}</td>
                    <td class="p-3">${escapeHtml(e.status || "Open")}</td>
                    <td class="p-3">${modeBadge}</td>
                    <td class="p-3 max-w-xs truncate text-slate-300" title="${escapeHtml(e.raw_message)}">${escapeHtml(e.raw_message)}</td>
                    <td class="p-3 whitespace-nowrap">
                        <button onclick="viewStoredTrace('${escapeHtml(e.enquiry_id)}')" class="px-2 py-1 bg-slate-800 hover:bg-slate-700 rounded text-[11px] text-cyan-300 border border-slate-700">Trace</button>
                    </td>
                </tr>
            `;
        }).join("");
    } catch (err) {
        tbody.innerHTML = `<tr><td colspan="8" class="p-4 text-center text-rose-400">Failed to load enquiries: ${escapeHtml(err.message)}</td></tr>`;
    }
}

async function viewStoredTrace(enquiryId) {
    const modal = document.getElementById("trace-modal");
    const title = document.getElementById("trace-modal-title");
    const body = document.getElementById("trace-modal-body");
    title.textContent = `Agent Trace — ${enquiryId}`;
    body.innerHTML = `<div class="text-slate-400">Loading stored trace...</div>`;
    modal.classList.remove("hidden");

    try {
        const res = await fetch(`/api/enquiries/${encodeURIComponent(enquiryId)}/traces`);
        const data = await res.json();
        const isMock = data.enquiry && data.enquiry.execution_mode === "mock_simulation";
        body.innerHTML = renderStepsHtml(data.agent_steps || [], isMock);
    } catch (err) {
        body.innerHTML = `<div class="text-rose-400">Error loading trace: ${escapeHtml(err.message)}</div>`;
    }
}

function closeTraceModal() {
    document.getElementById("trace-modal").classList.add("hidden");
}

async function loadKBFiles() {
    const container = document.getElementById("kb-files-list");
    try {
        const res = await fetch("/api/kb/files");
        const files = await res.json();
        if (!files || files.length === 0) {
            container.innerHTML = `<div class="text-slate-500">No files in knowledge base folder yet.</div>`;
            return;
        }
        container.innerHTML = files.map(f => `
            <div class="bg-slate-950 border border-slate-800 rounded-lg p-3 flex items-center justify-between">
                <div class="truncate font-mono text-slate-200">${escapeHtml(f.name)}</div>
                <span class="text-[10px] text-slate-400 ml-2 shrink-0">${(f.size_bytes / 1024).toFixed(1)} KB</span>
            </div>
        `).join("");
    } catch (err) {
        container.innerHTML = `<div class="text-rose-400">Error loading files: ${escapeHtml(err.message)}</div>`;
    }
}

async function uploadKBFile() {
    const fileInput = document.getElementById("kb-file-input");
    if (!fileInput.files || fileInput.files.length === 0) {
        alert("Please choose a file to upload.");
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
        showIngestResult(data);
        loadKBFiles();
    } catch (e) {
        alert("Error: " + e.message);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<i class="fa-solid fa-play mr-1.5"></i>Extract, Chunk & Index`;
    }
}

async function ingestGDriveFile() {
    const fileId = document.getElementById("kb-gdrive-input").value.trim();
    if (!fileId) {
        alert("Please enter a Google Drive File ID.");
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
        showIngestResult(data);
        loadKBFiles();
    } catch (e) {
        alert("Error: " + e.message);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<i class="fa-solid fa-cloud-arrow-down mr-1.5"></i>Download & Index`;
    }
}

function showIngestResult(data) {
    const box = document.getElementById("ingestion-result-box");
    const details = document.getElementById("ingestion-result-details");
    box.classList.remove("hidden");
    details.textContent = `File: ${data.file_name} | Chunks: ${data.chunks_indexed} | Duration: ${data.duration_ms}ms — ${data.message}`;
}

function openSettingsModal() {
    document.getElementById("settings-modal").classList.remove("hidden");
    loadSettingsIntoForm();
}

function closeSettingsModal() {
    document.getElementById("settings-modal").classList.add("hidden");
}

async function loadSettingsIntoForm() {
    try {
        const res = await fetch("/api/settings");
        const data = await res.json();
        if (data.GEMINI_MODEL) document.getElementById("cfg-gemini-model").value = data.GEMINI_MODEL;
        document.getElementById("cfg-offline-mock").value = data.OFFLINE_MOCK_MODE ? "True" : "False";
        document.getElementById("cfg-gemini-key-status").textContent = data.GEMINI_API_KEY_SET ? "(Configured)" : "(Not Set)";
        if (data.PINECONE_INDEX_NAME) document.getElementById("cfg-pinecone-index").value = data.PINECONE_INDEX_NAME;
        if (data.EMAIL_MODE) document.getElementById("cfg-email-mode").value = data.EMAIL_MODE;
        if (data.SMTP_USER) document.getElementById("cfg-smtp-user").value = data.SMTP_USER;
        if (data.SALES_EMAIL) document.getElementById("cfg-sales-email").value = data.SALES_EMAIL;
        if (data.SUPPORT_EMAIL) document.getElementById("cfg-support-email").value = data.SUPPORT_EMAIL;
        if (data.COMPLAINT_EMAIL) document.getElementById("cfg-complaint-email").value = data.COMPLAINT_EMAIL;
        if (data.BILLING_EMAIL) document.getElementById("cfg-billing-email").value = data.BILLING_EMAIL;
        if (data.GOOGLE_SHEET_ID) document.getElementById("cfg-sheet-id").value = data.GOOGLE_SHEET_ID;
    } catch (e) {
        console.error(e);
    }
}

async function saveSettings() {
    const payload = {
        settings: {
            LLM_PROVIDER: "gemini",
            GEMINI_MODEL: document.getElementById("cfg-gemini-model").value,
            OFFLINE_MOCK_MODE: document.getElementById("cfg-offline-mock").value,
            PINECONE_INDEX_NAME: document.getElementById("cfg-pinecone-index").value,
            EMAIL_MODE: document.getElementById("cfg-email-mode").value,
            SMTP_USER: document.getElementById("cfg-smtp-user").value,
            SALES_EMAIL: document.getElementById("cfg-sales-email").value,
            SUPPORT_EMAIL: document.getElementById("cfg-support-email").value,
            COMPLAINT_EMAIL: document.getElementById("cfg-complaint-email").value,
            BILLING_EMAIL: document.getElementById("cfg-billing-email").value,
            GOOGLE_SHEET_ID: document.getElementById("cfg-sheet-id").value
        }
    };

    const geminiKey = document.getElementById("cfg-gemini-key").value.trim();
    if (geminiKey) payload.settings.GEMINI_API_KEY = geminiKey;

    const pineconeKey = document.getElementById("cfg-pinecone-key").value.trim();
    if (pineconeKey) payload.settings.PINECONE_API_KEY = pineconeKey;

    try {
        const res = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const msg = await res.json();
        if (!res.ok) throw new Error(msg.detail || "Failed to save");
        const statusEl = document.getElementById("settings-status-msg");
        statusEl.textContent = msg.message;
        refreshHealthBanner();
        setTimeout(() => { statusEl.textContent = ""; closeSettingsModal(); }, 1000);
    } catch (e) {
        alert("Failed to save settings: " + e.message);
    }
}

async function testConnection(service) {
    try {
        const res = await fetch("/api/settings/test-connection", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ service })
        });
        const data = await res.json();
        alert(`${data.service}: ${data.connected ? "SUCCESS" : "FAILED"}\n${data.message}`);
    } catch (e) {
        alert("Test error: " + e.message);
    }
}
