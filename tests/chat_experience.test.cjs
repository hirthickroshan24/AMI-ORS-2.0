const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/app.js"), "utf8");
const template = fs.readFileSync(path.join(__dirname, "../app/templates/index.html"), "utf8");

function workspace() {
    const elements = new Map();
    const element = id => {
        if (!elements.has(id)) elements.set(id, {
            value: "", innerHTML: "", textContent: "", hidden: false, disabled: false,
            classList: { add() {} }, focus() {}, appendChild() {},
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
        URLSearchParams, setTimeout, clearTimeout,
        fetch: (url, options) => new Promise(resolve => requests.push({ url, options, resolve }))
    });
    vm.runInContext(source, context);
    context.refreshEscalationBadge = () => {};
    context.refreshHealthBanner = () => {};
    return { context, element, requests, session: () => vm.runInContext("sessionId", context) };
}

test("all five sample buttons fill an editable draft without sending", () => {
    const { context, element, requests } = workspace();
    const samples = ["sales", "support", "billing", "complaint", "multi"];
    const drafts = samples.map(sample => {
        assert.ok(template.includes(`setSamplePrompt('${sample}')`));
        context.setSamplePrompt(sample);
        return element("chat-input").value;
    });
    assert.equal(new Set(drafts).size, 5);
    assert.match(drafts[4], /account/i);
    assert.match(drafts[4], /charge/i);
    element("chat-input").value += " Please advise.";
    assert.equal(requests.length, 0);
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
