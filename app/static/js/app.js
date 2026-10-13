// AI Customer Support & Ingestion Platform - Client JS

const sessionId = "session-" + Math.random().toString(36).substring(2, 9);
const nodesList = [
    "trigger_chat", "classify_enquiry", "edit_fields", "store_enquiry",
    "email_notification", "route_by_category", "generate_reply", "chat_reply"
];

function switchTab(tabId) {
    document.getElementById("view-chat").classList.add("hidden");
    document.getElementById("view-enquiries").classList.add("hidden");
    document.getElementById("view-knowledge").classList.add("hidden");

    document.getElementById("tab-btn-chat").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium text-slate-300 hover:bg-slate-700/60 transition";
    document.getElementById("tab-btn-enquiries").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium text-slate-300 hover:bg-slate-700/60 transition";
    document.getElementById("tab-btn-knowledge").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium text-slate-300 hover:bg-slate-700/60 transition";

    if (tabId === 'chat') {
        document.getElementById("view-chat").classList.remove("hidden");
        document.getElementById("tab-btn-chat").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium bg-blue-600 text-white shadow-sm transition";
    } else if (tabId === 'enquiries') {
        document.getElementById("view-enquiries").classList.remove("hidden");
        document.getElementById("tab-btn-enquiries").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium bg-blue-600 text-white shadow-sm transition";
        loadEnquiries();
    } else if (tabId === 'knowledge') {
        document.getElementById("view-knowledge").classList.remove("hidden");
        document.getElementById("tab-btn-knowledge").className = "px-3.5 py-1.5 rounded-lg text-sm font-medium bg-blue-600 text-white shadow-sm transition";
    }
}

function setSamplePrompt(type) {
    const input = document.getElementById("chat-input");
    if (type === 'sales') {
        input.value = "Hi, we are looking to upgrade to the Enterprise plan for 75 team members. What is your custom pricing and SLA?";
    } else if (type === 'support') {
        input.value = "Hello, my team is getting an authentication timeout error when configuring the API key. How do we resolve this?";
    } else if (type === 'complaint') {
        input.value = "I am extremely disappointed. Our service has been failing all morning and my previous ticket was ignored. I want to speak to a manager immediately or cancel.";
    }
    input.focus();
}

function resetPipelineNodes() {
    nodesList.forEach(id => {
        const el = document.getElementById("node-" + id);
        const badge = document.getElementById("badge-" + id);
        if (el) {
            el.className = "workflow-node group";
        }
        if (badge) {
            badge.innerText = "WAITING";
            badge.className = "node-badge";
        }
    });
}

async function handleChatSubmit(e) {
    e.preventDefault();
    const input = document.getElementById("chat-input");
    const msg = input.value.trim();
    if (!msg) return;

    const userName = document.getElementById("user-name").value || "Alex Smith";
    const userEmail = document.getElementById("user-email").value || "alex@example.com";

    // 1. Append user message to chat UI
    appendChatMessage("user", userName, msg);
    input.value = "";

    // 2. Prepare pipeline tracker UI
    resetPipelineNodes();
    document.getElementById("typing-indicator").classList.remove("hidden");
    document.getElementById("pipeline-status-text").innerText = "Executing workflow pipeline...";
    document.getElementById("chat-send-btn").disabled = true;

    // Simulate node execution start
    document.getElementById("node-trigger_chat").classList.add("node-running");
    document.getElementById("badge-trigger_chat").innerText = "RUNNING";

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

        // Animate pipeline nodes with traces
        await renderPipelineTraces(data.pipeline_trace);

        // Update Enquiry ID in trace header
        document.getElementById("trace-enquiry-id").innerText = data.enquiry_id;
        document.getElementById("pipeline-status-text").innerText = `Completed in ${data.pipeline_trace.reduce((a, c) => a + c.duration_ms, 0).toFixed(0)}ms (Category: ${data.category})`;

        // Append assistant response to chat UI
        appendChatMessage("assistant", "AI Agent", data.reply, data.category, data.retrieved_sources);

    } catch (err) {
        console.error(err);
        appendChatMessage("assistant", "System", `⚠️ Workflow Error: ${err.message}`);
        document.getElementById("pipeline-status-text").innerText = "Workflow encountered an error";
    } finally {
        document.getElementById("typing-indicator").classList.add("hidden");
        document.getElementById("chat-send-btn").disabled = false;
    }
}

async function renderPipelineTraces(traces) {
    const traceContainer = document.getElementById("trace-container");
    traceContainer.innerHTML = "";

    for (let i = 0; i < traces.length; i++) {
        const trace = traces[i];
        const nodeEl = document.getElementById("node-" + trace.node_id);
        const badgeEl = document.getElementById("badge-" + trace.node_id);

        if (nodeEl) {
            nodeEl.classList.remove("node-running");
            if (trace.status === "success") {
                nodeEl.classList.add("node-success");
            } else if (trace.status === "warning") {
                nodeEl.classList.add("node-warning");
            } else {
                nodeEl.classList.add("node-failed");
            }
        }

        if (badgeEl) {
            badgeEl.innerText = `${trace.duration_ms.toFixed(0)}ms`;
            badgeEl.className = `node-badge ${trace.status === 'success' ? 'text-emerald-400 bg-emerald-950/60' : 'text-amber-400 bg-amber-950/60'}`;
        }

        // Render in trace container
        const traceCard = document.createElement("div");
        traceCard.className = "bg-slate-900 border border-slate-700/80 rounded-lg p-3 space-y-1";
        traceCard.innerHTML = `
            <div class="flex items-center justify-between">
                <span class="font-bold text-slate-200 flex items-center gap-1.5">
                    <i class="fa-solid fa-circle-check ${trace.status === 'success' ? 'text-emerald-400' : 'text-amber-400'} text-[10px]"></i>
                    ${trace.node_name}
                </span>
                <span class="text-[10px] text-slate-400 font-mono">${trace.duration_ms.toFixed(1)}ms</span>
            </div>
            <p class="text-slate-300 text-[11px]">${trace.message}</p>
            ${trace.data ? `<pre class="mt-1 bg-slate-950 p-2 rounded text-[10px] text-slate-400 overflow-x-auto">${JSON.stringify(trace.data, null, 2)}</pre>` : ''}
        `;
        traceContainer.appendChild(traceCard);
        traceContainer.scrollTop = traceContainer.scrollHeight;

        // Small delay for smooth visual animation
        await new Promise(r => setTimeout(r, 60));
    }
}

function appendChatMessage(role, sender, text, category, sources) {
    const messages = document.getElementById("chat-messages");
    const isUser = role === "user";

    const bubble = document.createElement("div");
    bubble.className = `flex items-start space-x-3 ${isUser ? 'flex-row-reverse space-x-reverse' : ''}`;

    let categoryPill = "";
    if (category) {
        let color = "bg-slate-700 text-slate-300";
        if (category === "Sales") color = "bg-emerald-500/20 text-emerald-400 border border-emerald-500/30";
        if (category === "Support") color = "bg-sky-500/20 text-sky-400 border border-sky-500/30";
        if (category === "Complaint") color = "bg-rose-500/20 text-rose-400 border border-rose-500/30";
        categoryPill = `<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold ${color} ml-2">${category}</span>`;
    }

    let citationsHtml = "";
    if (sources && sources.length > 0) {
        citationsHtml = `
            <div class="mt-2.5 pt-2 border-t border-slate-600/50 text-[11px] text-slate-400">
                <div class="font-semibold text-cyan-400 mb-1 flex items-center gap-1"><i class="fa-solid fa-book-open"></i> Retrieved Knowledge Base Sources:</div>
                <div class="space-y-1">
                    ${sources.map(s => `<div class="bg-slate-900/60 p-1.5 rounded border border-slate-700/60 font-mono text-[10px]">📌 <strong>${s.source}</strong> (similarity: ${s.score})</div>`).join('')}
                </div>
            </div>
        `;
    }

    bubble.innerHTML = `
        <div class="w-8 h-8 rounded-full ${isUser ? 'bg-blue-600 text-white' : 'bg-indigo-600/30 border border-indigo-500/40 text-indigo-300'} flex items-center justify-center text-xs shrink-0 font-bold">
            ${isUser ? '<i class="fa-solid fa-user"></i>' : '<i class="fa-solid fa-robot"></i>'}
        </div>
        <div class="${isUser ? 'bg-blue-600 text-white rounded-tr-none' : 'bg-slate-700/60 border border-slate-600/50 text-slate-200 rounded-tl-none'} rounded-2xl p-3.5 max-w-[85%] text-sm shadow-md">
            <div class="flex items-center justify-between text-xs mb-1 opacity-80">
                <span class="font-semibold">${sender}</span>
                ${categoryPill}
            </div>
            <div class="whitespace-pre-wrap leading-relaxed">${text}</div>
            ${citationsHtml}
        </div>
    `;

    messages.appendChild(bubble);
    messages.scrollTop = messages.scrollHeight;
}

async function loadEnquiries() {
    const tbody = document.getElementById("enquiries-tbody");
    tbody.innerHTML = `<tr><td colspan="7" class="p-4 text-center text-slate-500">Loading...</td></tr>`;

    try {
        const res = await fetch("/api/enquiries");
        const list = await res.json();
        if (!list || list.length === 0) {
            tbody.innerHTML = `<tr><td colspan="7" class="p-6 text-center text-slate-500">No enquiries stored yet. Send a message in chat to generate one!</td></tr>`;
            return;
        }

        tbody.innerHTML = list.reverse().map(e => {
            let catColor = "bg-slate-700 text-slate-300";
            if (e.category === "Sales") catColor = "bg-emerald-500/20 text-emerald-400";
            if (e.category === "Support") catColor = "bg-sky-500/20 text-sky-400";
            if (e.category === "Complaint") catColor = "bg-rose-500/20 text-rose-400";

            return `
                <tr class="hover:bg-slate-800/60 transition">
                    <td class="p-3 font-mono font-bold text-blue-400">${e.enquiry_id}</td>
                    <td class="p-3">
                        <div class="font-medium text-slate-100">${e.user_name}</div>
                        <div class="text-[10px] text-slate-400">${e.user_email}</div>
                    </td>
                    <td class="p-3"><span class="px-2 py-0.5 rounded text-[10px] font-semibold ${catColor}">${e.category}</span></td>
                    <td class="p-3"><span class="font-mono">${e.priority}</span></td>
                    <td class="p-3">${e.sentiment}</td>
                    <td class="p-3 max-w-xs truncate text-slate-300" title="${e.raw_message}">${e.raw_message}</td>
                    <td class="p-3 text-slate-400 text-[10px] whitespace-nowrap">${e.created_at}</td>
                </tr>
            `;
        }).join('');
    } catch (err) {
        tbody.innerHTML = `<tr><td colspan="7" class="p-4 text-center text-rose-400">Failed to load enquiries: ${err.message}</td></tr>`;
    }
}

async function uploadKBFile() {
    const fileInput = document.getElementById("kb-file-input");
    if (!fileInput.files || fileInput.files.length === 0) {
        alert("Please choose a file to upload.");
        return;
    }
    const file = fileInput.files[0];
    const formData = new FormData();
    formData.append("file", file);

    const btn = document.getElementById("kb-upload-btn");
    btn.disabled = true;
    btn.innerText = "Indexing into Pinecone...";

    try {
        const res = await fetch("/api/ingest", {
            method: "POST",
            body: formData
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Ingestion failed");

        showIngestResult(data);
    } catch (e) {
        alert("Error: " + e.message);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<i class="fa-solid fa-play mr-1.5"></i>Execute Indexing to Pinecone`;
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
    btn.innerText = "Downloading & Indexing...";

    try {
        const res = await fetch("/api/ingest", {
            method: "POST",
            body: formData
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || "Google Drive Ingestion failed");

        showIngestResult(data);
    } catch (e) {
        alert("Error: " + e.message);
    } finally {
        btn.disabled = false;
        btn.innerHTML = `<i class="fa-solid fa-cloud-arrow-down mr-1.5"></i>Download & Index to Pinecone`;
    }
}

function showIngestResult(data) {
    const box = document.getElementById("ingestion-result-box");
    const details = document.getElementById("ingestion-result-details");
    box.classList.remove("hidden");
    details.innerText = `File: ${data.file_name} | Chunks Indexed: ${data.chunks_indexed} | Duration: ${data.duration_ms}ms\nMessage: ${data.message}`;
}

// Settings modal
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
        if (data.LLM_PROVIDER) document.getElementById("cfg-llm-provider").value = data.LLM_PROVIDER;
        if (data.PINECONE_INDEX_NAME) document.getElementById("cfg-pinecone-index").value = data.PINECONE_INDEX_NAME;
        if (data.SMTP_USER) document.getElementById("cfg-smtp-user").value = data.SMTP_USER;
        if (data.SALES_EMAIL) document.getElementById("cfg-sales-email").value = data.SALES_EMAIL;
        if (data.SUPPORT_EMAIL) document.getElementById("cfg-support-email").value = data.SUPPORT_EMAIL;
        if (data.COMPLAINT_EMAIL) document.getElementById("cfg-complaint-email").value = data.COMPLAINT_EMAIL;
        if (data.GOOGLE_SHEET_ID) document.getElementById("cfg-sheet-id").value = data.GOOGLE_SHEET_ID;
    } catch (e) {
        console.error(e);
    }
}

async function saveSettings() {
    const payload = {
        settings: {
            LLM_PROVIDER: document.getElementById("cfg-llm-provider").value,
            PINECONE_INDEX_NAME: document.getElementById("cfg-pinecone-index").value,
            SMTP_USER: document.getElementById("cfg-smtp-user").value,
            SALES_EMAIL: document.getElementById("cfg-sales-email").value,
            SUPPORT_EMAIL: document.getElementById("cfg-support-email").value,
            COMPLAINT_EMAIL: document.getElementById("cfg-complaint-email").value,
            GOOGLE_SHEET_ID: document.getElementById("cfg-sheet-id").value
        }
    };

    const openaiKey = document.getElementById("cfg-openai-key").value.trim();
    if (openaiKey) payload.settings.OPENAI_API_KEY = openaiKey;

    const geminiKey = document.getElementById("cfg-gemini-key").value.trim();
    if (geminiKey) payload.settings.GEMINI_API_KEY = geminiKey;

    const pineconeKey = document.getElementById("cfg-pinecone-key").value.trim();
    if (pineconeKey) payload.settings.PINECONE_API_KEY = pineconeKey;

    const smtpPwd = document.getElementById("cfg-smtp-pwd").value.trim();
    if (smtpPwd) payload.settings.SMTP_PASSWORD = smtpPwd;

    try {
        const res = await fetch("/api/settings", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload)
        });
        const msg = await res.json();
        const statusEl = document.getElementById("settings-status-msg");
        statusEl.innerText = "✅ " + msg.message;
        setTimeout(() => { statusEl.innerText = ""; closeSettingsModal(); }, 1200);
    } catch (e) {
        alert("Failed to save settings: " + e.message);
    }
}

async function testConnection(service) {
    try {
        const res = await fetch("/api/settings/test-connection", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ service: service })
        });
        const data = await res.json();
        alert(`${data.service} Test: ${data.connected ? 'SUCCESS ✅' : 'FAILED ❌'}\n${data.message}`);
    } catch (e) {
        alert("Test error: " + e.message);
    }
}
