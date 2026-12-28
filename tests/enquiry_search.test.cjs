const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const vm = require("node:vm");

const source = fs.readFileSync(path.join(__dirname, "../app/static/js/app.js"), "utf8");

function dashboard() {
    const elements = {
        "enquiries-tbody": { innerHTML: "" },
        "enquiry-filter-category": { value: "" },
        "enquiry-search-input": { value: "" }
    };
    const requests = [];
    const context = vm.createContext({
        document: { addEventListener() {}, getElementById: id => elements[id] },
        URLSearchParams, setTimeout, clearTimeout,
        fetch: url => new Promise(resolve => requests.push({
            url, respond: rows => resolve({ ok: true, json: async () => rows })
        }))
    });
    vm.runInContext(source, context);
    return { context, elements, requests, body: elements["enquiries-tbody"] };
}

test("search and category are sent together, and clearing restores the list", async () => {
    const { context, elements, requests, body } = dashboard();
    elements["enquiry-filter-category"].value = "Billing";
    elements["enquiry-search-input"].value = "  Zoë  ";
    const search = context.loadEnquiries();
    const params = new URL(requests[0].url, "http://localhost").searchParams;
    assert.equal(params.get("category"), "Billing");
    assert.equal(params.get("search"), "Zoë");
    requests[0].respond([]);
    await search;
    assert.match(body.innerHTML, /No matching enquiries found/);

    elements["enquiry-search-input"].value = "";
    elements["enquiry-filter-category"].value = "";
    const clear = context.loadEnquiries();
    const cleared = new URL(requests[1].url, "http://localhost").searchParams;
    assert.equal(cleared.has("search"), false);
    assert.equal(cleared.has("category"), false);
    requests[1].respond([{ enquiry_id: "ENQ-1", user_name: "Customer" }]);
    await clear;
    assert.match(body.innerHTML, /ENQ-1/);
});

test("older responses cannot overwrite a newer search or clear", async () => {
    const { context, elements, requests, body } = dashboard();
    const old = context.loadEnquiries();
    elements["enquiry-search-input"].value = "invalid";
    const newer = context.loadEnquiries();
    requests[1].respond([]);
    await newer;
    requests[0].respond([{ enquiry_id: "OLD" }]);
    await old;
    assert.match(body.innerHTML, /No matching enquiries found/);
    assert.doesNotMatch(body.innerHTML, /OLD/);
});

test("typing invalidates a pending response before the debounce fires", async () => {
    const { context, elements, requests, body } = dashboard();
    const old = context.loadEnquiries();
    elements["enquiry-search-input"].value = "new";
    context.debouncedLoadEnquiries();
    requests[0].respond([{ enquiry_id: "OLD" }]);
    await old;
    assert.doesNotMatch(body.innerHTML, /OLD/);
    elements["enquiry-search-input"].value = "";
    context.debouncedLoadEnquiries();
    requests[1].respond([]);
});

test("loads subsequent pages before rendering the ledger", async () => {
    const { context, requests, body } = dashboard();
    const loading = context.loadEnquiries();
    requests[0].respond(Array.from({ length: 500 }, (_, i) => ({ enquiry_id: `ENQ-${i}` })));
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(new URL(requests[1].url, "http://localhost").searchParams.get("offset"), "500");
    requests[1].respond([{ enquiry_id: "ENQ-LAST" }]);
    await loading;
    assert.match(body.innerHTML, /ENQ-LAST/);
});

test("dashboard reads recover from a transient connection failure", async () => {
    let attempts = 0;
    const context = vm.createContext({
        document: { addEventListener() {} }, TypeError,
        setTimeout: callback => { queueMicrotask(callback); },
        fetch: async () => {
            if (++attempts === 1) throw new TypeError("Failed to fetch");
            return { ok: true, status: 200 };
        }
    });
    vm.runInContext(source, context);
    const response = await context.fetchDashboardResource("/api/enquiries");
    assert.equal(response.status, 200);
    assert.equal(attempts, 2);
});

test("unavailable escalation count is not reported as zero", async () => {
    const badge = { textContent: "0", title: "" };
    let attempts = 0;
    const context = vm.createContext({
        document: { addEventListener() {}, getElementById: () => badge }, TypeError,
        setTimeout: callback => { queueMicrotask(callback); },
        fetch: async () => { attempts++; throw new TypeError("Failed to fetch"); }
    });
    vm.runInContext(source, context);
    await context.refreshEscalationBadge();
    assert.equal(attempts, 3);
    assert.equal(badge.textContent, "—");
    assert.match(badge.title, /unavailable/);
});

test("dashboard reads do not retry HTTP errors", async () => {
    let attempts = 0;
    const context = vm.createContext({
        document: { addEventListener() {} },
        fetch: async () => { attempts++; return { ok: false, status: 500 }; }
    });
    vm.runInContext(source, context);
    const response = await context.fetchDashboardResource("/api/enquiries");
    assert.equal(response.status, 500);
    assert.equal(attempts, 1);
});
