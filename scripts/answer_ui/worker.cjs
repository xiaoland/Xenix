"use strict";
// Only the TypeScript parser sees source in Node. Execute compiled code inside
// a fresh QuickJS Wasm context, with no host functions or module loader.
const { createInterface } = require("node:readline");
const { getQuickJS } = require("quickjs-emscripten");
const ts = require("typescript");

const prelude = `
"use strict";
const Stack="stack", Row="row", Text="text", Button="button", Draft="draft", Reply="reply", Replies="replies",
      Slider="slider", Select="select", Table="table", Bar="bar", Progress=Bar,
      Metric="metric", Delta="delta", Disclosure="disclosure", Choice="choice", Trend="trend";
const states = [];
let cursor, actions;
function useState(initial) {
    const key = cursor++;
    if (key === states.length) states.push(typeof initial === "function" ? initial() : initial);
    return [states[key], next => { states[key] = typeof next === "function" ? next(states[key]) : next; }];
}
function element(kind, props, ...children) {
    const p = props || {};
    const parts = children.flat(Infinity).filter(v => v != null && typeof v !== "boolean");
    const label = () => parts.join("");
    if (kind === Stack || kind === Row || kind === Disclosure) {
        const group = {kind, children: parts.map(v => typeof v === "object" ? v : {kind:Text, text:String(v)})};
        if (kind === Disclosure) Object.assign(group, {label:p.label, open:p.open});
        return group;
    }
    if (kind === Text) return {kind, text:parts.length ? label() : (p.text ?? ""), heading:p.heading};
    if (kind === Draft) return {kind, text:p.text, prompt:p.prompt};
    if (kind === Reply) return {kind, text:p.text, label:p.label, attach:p.attach};
    if (kind === Replies) return {kind, children: parts.map(v => typeof v === "object" ? v : {kind:Reply, text:String(v)})};
    if (kind === Metric) return {kind, label:p.label, value:p.value, unit:p.unit, detail:p.detail,
                                 baseline:p.baseline, baselineLabel:p.baselineLabel};
    if (kind === Delta) return {kind, label:p.label, value:p.value, unit:p.unit};
    if (kind === Bar) return {kind, label:p.label, value:p.value, max:p.max, unit:p.unit};
    if (kind === Trend) return {kind, label:p.label, points:p.points, cursor:p.cursor, step:p.step};
    if (kind === Table) {
        if (p.onSelect != null && typeof p.onSelect !== "function") throw Error("invalid table callback");
        // Rows are objects keyed by column name (or arrays in column order); columns fix the order.
        const cells = row => Array.isArray(row) ? row : p.columns.map(name => row[name]);
        const rowData = p.rows.map(row => cells(row).map(v => typeof v === "number" ? v : String(v ?? "")));
        const column = c => typeof c === "string" ? p.columns.indexOf(c) : c;
        const action = p.onSelect == null ? undefined : actions.push(p.onSelect)-1;
        return {kind, columns:p.columns, rows:rowData, totals:p.totals && p.totals.map(column),
                barColumn:p.barColumn == null ? p.barColumn : column(p.barColumn),
                highlight:p.highlight, action};
    }
    const callback = kind === Button ? p.onClick : p.onChange;
    if (typeof callback !== "function") throw Error("missing callback");
    const action = actions.push(callback)-1;
    if (kind === Button) return {kind, label:label(), action, selected:p.selected};
    if (kind === Slider) return {kind, label:p.label, action, value:p.value, min:p.min, max:p.max, step:p.step, unit:p.unit};
    if (kind === Choice) return {kind, label:p.label, action, value:p.value, options:p.options, hints:p.hints};
    if (kind === Select) return {kind, label:p.label, action, value:p.value, options:p.options};
    throw Error("unknown element");
}
function render(action, value) {
    if (action !== undefined) actions[action](value);
    cursor = 0;
    actions = [];
    return JSON.stringify(Answer());
}
`;

function transpile(source) {
    const result = ts.transpileModule(source, {
        fileName: "answer.jsx", reportDiagnostics: true,
        compilerOptions: {
            jsx: ts.JsxEmit.React, jsxFactory: "element",
            target: ts.ScriptTarget.ES2020, module: ts.ModuleKind.None
        }
    });
    return result.diagnostics.length ? null : result.outputText;
}

function program(code, rows) {
    // Parse as data inside the guest. No user input is evaluated by the host.
    return prelude + "const rows = JSON.parse(" + JSON.stringify(rows || "[]") + ");\n" + code + "\nrender()";
}

function compile(source, rows) {
    const code = transpile(source);
    return code === null ? null : program(code, rows);
}

// An answer document: scripts run first, then each part renders in order. A component that
// does not compile or throws becomes a "broken" node; the rest of the answer still shows.
function compileDocument(parts, rows) {
    const scripts = transpile(parts.filter(([kind]) => kind === "script").map(([, body]) => body).join("\n;\n"));
    if (scripts === null) return null;
    const children = parts.filter(([kind]) => kind !== "script").map(([kind, body]) => {
        if (kind === "markdown") return JSON.stringify({kind:"markdown", text:body});
        const part = kind === "jsx" ? transpile("(" + body + "\n)") : null;
        if (part === null) return JSON.stringify({kind:"broken"});
        return "__part(() => " + part.trim().replace(/;$/, "") + ")";
    });
    return program("function __part(build) {\n    try { return build(); } catch (error) { return {kind:\"broken\"}; }\n}\n"
        + "function Answer() {\n" + scripts + "\nreturn {kind:\"document\", children:[" + children.join(",\n") + "]};\n}", rows);
}

async function main() {
    const engine = await getQuickJS();
    let vm = null, deadline;
    // Each loaded answer runs in a fresh context; a preview reloads as more of it is written.
    function fresh() {
        if (vm) vm.dispose();
        vm = engine.newContext();
        vm.runtime.setMemoryLimit(8 * 1024 * 1024);
        vm.runtime.setMaxStackSize(320 * 1024);
        vm.runtime.setInterruptHandler(() => performance.now() > deadline);
    }
    const lines = createInterface({input:process.stdin});
    for await (const line of lines) {
        const {version, source, parts, rows, action, value} = JSON.parse(line);
        if (version !== 1) return fail("invalid");
        if (parts !== undefined || source !== undefined) fresh();
        else if (vm === null) return fail("invalid");
        const code = parts !== undefined ? compileDocument(parts, rows)
            : source !== undefined ? compile(source, rows)
            : "render(" + action + "," + JSON.stringify(value) + ")";
        if (code === null) return fail("compile");
        deadline = performance.now() + 150;
        const result = vm.evalCode(code);
        if (result.error) {
            result.error.dispose();
            return fail(performance.now() >= deadline ? "timeout" : "runtime");
        }
        if (vm.typeof(result.value) !== "string") return fail("invalid");
        const tree = vm.getString(result.value);
        result.value.dispose();
        if (Buffer.byteLength(tree) > 32768) return fail("oversize");
        process.stdout.write(JSON.stringify({version:1, tree}) + "\n");
    }
    if (vm) vm.dispose();
}

function fail(error) {
    process.stdout.write(JSON.stringify({version:1, error}) + "\n");
}

main().catch(() => fail("worker"));
