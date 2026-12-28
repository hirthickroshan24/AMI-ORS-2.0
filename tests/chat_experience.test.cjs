const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/app.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "../app/templates/index.html"), "utf8");

function workspace() {
    const elements = new Map();
    const listeners = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, {
            value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
            children: [], classList: { add() {} }, focus() {}, appendChild(child) { this.children.push(child); },
            addEventListener(type, fn) { const list = listeners.get(id + type) || []; list.push(fn); listeners.set(id + type, list); },
            contains(button) { return this.buttons?.includes(button); },
            querySelectorAll() { return this.buttons || []; },
            setCustomValidity(message) { this.validityMessage = message; },
            reportValidity() { return !this.validityMessage && this.valid !== false; }
        });
        return elements.get(id);
    };
    element("user-name").value = "Alex Rivera";
    element("user-email").value = "alex.rivera@example.com";
    const requests = [];
    const context = vm.createContext({
        document: { addEventListener() {}, getElementById: element, createElement: () => ({}) },
        URLSearchParams, AbortController, setTimeout, clearTimeout,
        fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve }))
    });
    vm.runInContext(source, context);
    const buttons = ["sales", "support", "billing", "complaint", "multi"].map(sample => ({ dataset: { sample }, disabled: false }));
    element("quick-queries").buttons = buttons;
    let lastSubmit;
    element("chat-form").requestSubmit = () => { lastSubmit = context.handleChatSubmit({ preventDefault() {} }); };
    context.refreshEscalationBadge = () => {};
    context.refreshHealthBanner = () => {};
    const click = (button, detail = 1) => {
        for (const fn of listeners.get("quick-queriesclick") || []) fn({ detail, target: { closest: () => button } });
    };
    return { context, element, requests, buttons, click, lastSubmit: () => lastSubmit,
        listenerCount: () => (listeners.get("quick-queriesclick") || []).length,
        session: () => vm.runInContext("sessionId", context) };
}

test("quick enquiries submit once, remain accessible after New Chat and use the normal path", async () => {
    const { context, element, requests, buttons, click, lastSubmit, listenerCount } = workspace();
    const expected = ["Show me your pricing plans.", "My dashboard is slow.", "I was charged twice.",
        "I want to speak to a manager.", "I cannot log in and I was charged twice."];
    context.bindQuickQueries();
    context.bindQuickQueries();
    assert.equal(listenerCount(), 1);
    for (const [i, button] of buttons.entries()) {
        assert.ok(template.includes(`data-sample="${button.dataset.sample}"`));
        click(button);
        assert.equal(requests.length, i + 1);
        assert.equal(JSON.parse(requests[i].options.body).message, expected[i]);
        assert.ok(buttons.every(b => b.disabled));
        click(button, 2);
        assert.equal(requests.length, i + 1);
        requests[i].resolve({ ok: true, json: async () => ({ reply: "Done", agent_steps: [], pipeline_trace: [], is_mock: true }) });
        await lastSubmit();
        click(button, 2);
        assert.equal(requests.length, i + 1);
    }
    context.startNewChat();
    click(buttons[0], 0); // Keyboard activation
    assert.equal(requests.length, 6);
    requests[5].resolve({ ok: true, json: async () => ({ reply: "Done", agent_steps: [], pipeline_trace: [], is_mock: true }) });
    await lastSubmit();
});

test("invalid customer details prevent submission", async () => {
    const { context, element, requests } = workspace();
    element("chat-input").value = "Please review my invoice";
    element("user-name").value = "  ";
    await context.handleChatSubmit({ preventDefault() {} });
    assert.equal(requests.length, 0);
    element("user-name").value = "Alex";
    element("user-email").valid = false;
    await context.handleChatSubmit({ preventDefault() {} });
    assert.equal(requests.length, 0);
});

test("multi-turn chat retains its session; New Chat ignores an old response", async () => {
    const { context, element, requests, session } = workspace();
    const initial = session();
    const submit = message => {
        element("chat-input").value = message;
        return context.handleChatSubmit({ preventDefault() {} });
    };
    const response = { reply: "Response", agent_steps: [], pipeline_trace: [], is_mock: true };
    const first = submit("First");
    requests[0].resolve({ ok: true, json: async () => response });
    await first;
    const second = submit("Follow-up");
    assert.equal(JSON.parse(requests[1].options.body).session_id, initial);
    context.startNewChat();
    assert.notEqual(session(), initial);
    requests[1].resolve({ ok: true, json: async () => response });
    await second;
    assert.equal(element("trace-enquiry-id").textContent, "READY");
    assert.equal(element("chat-send-btn").disabled, false);
    const third = submit("New enquiry");
    assert.equal(JSON.parse(requests[2].options.body).session_id, session());
    requests[2].resolve({ ok: true, json: async () => response });
    await third;
});

test("chat timeout restores controls without retrying the submission", async () => {
    const { context, element, requests } = workspace();
    let expire;
    context.setTimeout = callback => { expire = callback; return 1; };
    context.fetch = (url, options) => new Promise((resolve, reject) => {
        requests.push({ url, options });
        options.signal.addEventListener("abort", () => reject(Object.assign(new Error("aborted"), { name: "AbortError" })));
    });
    element("chat-input").value = "Help with login";
    const pending = context.handleChatSubmit({ preventDefault() {} });
    expire();
    await pending;
    assert.equal(requests.length, 1);
    assert.equal(element("chat-send-btn").disabled, false);
    assert.equal(element("typing-indicator").hidden, true);
    assert.equal(element("pipeline-status-text").textContent, "Recoverable timeout");
});

test("retrying a failed submission reuses its ID and restores the draft", async () => {
    const { context, element, requests } = workspace();
    element("chat-input").value = "Account and billing issue";
    const first = context.handleChatSubmit({ preventDefault() {} });
    requests[0].resolve({ ok: false, status: 504, json: async () => ({ detail: "Timed out" }) });
    await first;
    assert.equal(element("chat-input").value, "Account and billing issue");
    const retry = context.handleChatSubmit({ preventDefault() {} });
    assert.equal(JSON.parse(requests[0].options.body).request_id, JSON.parse(requests[1].options.body).request_id);
    requests[1].resolve({ ok: true, json: async () => ({ reply: "Done", agent_steps: [], pipeline_trace: [], is_mock: true }) });
    await retry;
});

test("recovered responses show a local confirmation and restore controls", async () => {
    const { context, element, requests } = workspace();
    element("chat-input").value = "Please check my invoice";
    const pending = context.handleChatSubmit({ preventDefault() {} });
    requests[0].resolve({ ok: true, json: async () => ({
        reply: "Ticket was saved. Routing not confirmed.", enquiry_id: "ENQ-test",
        ticket_logged: true, category: "Billing", priority: "Medium", sentiment: "Neutral",
        routed_to: "Routing not confirmed", execution_mode: "local_action_confirmation",
        agent_steps: [{ tool_name: "local_action_confirmation", status: "warning",
            decision_summary: "Saved actions checked", duration_ms: 0 }],
        pipeline_trace: [], retrieved_sources: [], is_mock: false
    }) });
    await pending;
    assert.match(element("pipeline-status-text").textContent, /CONFIRMED ACTIONS/);
    assert.match(element("trace-container").innerHTML, /Local action confirmation/);
    assert.doesNotMatch(element("trace-container").innerHTML, /Live Gemini Agent/);
    assert.equal(element("chat-send-btn").disabled, false);
});

test("structured timeout distinguishes verified absence from unknown status and retains retry IDs", async () => {
    const { context, element, requests } = workspace();
    const submit = message => {
        element("chat-input").value = message;
        return context.handleChatSubmit({ preventDefault() {} });
    };
    const first = submit("Slow dashboard");
    requests[0].resolve({ ok: false, status: 504, json: async () => ({ recoverable: true,
        reason: "timeout", submission_state: "not_saved", diagnostic_reference: "testref" }) });
    await first;
    let html = element("chat-messages").children.at(-1).innerHTML;
    assert.match(html, /Recoverable Timeout/);
    assert.match(html, /No ticket was saved/);
    assert.match(html, /testref/);
    assert.match(html, /Open Stored Enquiries/);
    const other = submit("Other question");
    requests[1].resolve({ ok: true, json: async () => ({ reply: "Done", agent_steps: [], pipeline_trace: [], is_mock: true }) });
    await other;
    const retry = submit("Slow dashboard");
    assert.equal(JSON.parse(requests[0].options.body).request_id, JSON.parse(requests[2].options.body).request_id);
    requests[2].resolve({ ok: false, status: 503, json: async () => ({ recoverable: true, submission_state: "unknown" }) });
    await retry;
    html = element("chat-messages").children.at(-1).innerHTML;
    assert.match(html, /Ticket status could not be confirmed/);
    assert.doesNotMatch(html, /No ticket was saved/);
});

test("partial confirmations are labelled separately from complete confirmations", async () => {
    const { context, element, requests } = workspace();
    element("chat-input").value = "Please help";
    const pending = context.handleChatSubmit({ preventDefault() {} });
    requests[0].resolve({ ok: true, json: async () => ({ reply: "Routing has not been confirmed.",
        enquiry_id: "ENQ-test", ticket_logged: true, category: "Support", priority: "Medium", sentiment: "Neutral",
        routed_to: "Routing not confirmed", execution_mode: "local_action_confirmation", pipeline_trace: [],
        agent_steps: [{ tool_name: "local_action_confirmation", tool_output: { partial: true }, duration_ms: 0 }] }) });
    await pending;
    assert.match(element("pipeline-status-text").textContent, /PARTIAL ACTION CONFIRMATION/);
    assert.match(element("chat-messages").children.at(-1).innerHTML, /Partial action confirmation/);
});

test("local fallback is labelled accurately and keeps the normal chat controls", async () => {
    const { context, element, requests, buttons, click, lastSubmit } = workspace();
    context.bindQuickQueries();
    click(buttons[1]);
    assert.ok(element("chat-send-btn").disabled);
    requests[0].resolve({ ok: true, json: async () => ({ reply: "Ticket saved.", enquiry_id: "ENQ-test",
        ticket_logged: true, category: "Support", priority: "Medium", sentiment: "Neutral", routed_to: "Technical Support",
        execution_mode: "local_fallback", pipeline_trace: [], agent_steps: [{ tool_name: "local_action_confirmation",
            tool_output: { partial: false }, status: "warning", duration_ms: 0 }] }) });
    await lastSubmit();
    assert.match(element("pipeline-status-text").textContent, /LOCAL FALLBACK/);
    assert.match(element("chat-messages").children.at(-1).innerHTML, /Local fallback/);
    assert.match(element("trace-container").innerHTML, /Local fallback/);
    assert.equal(element("chat-send-btn").disabled, false);
    assert.ok(buttons.every(b => !b.disabled));
});
