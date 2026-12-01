// SimOS no navegador: o shell Python roda no Pyodide (WebAssembly) e o xterm.js faz o papel do terminal.
"use strict";

const IMAGE = "/persist/simos.img";
const APP_DIR = "/home/pyodide/simos";

const statusEl = document.getElementById("status");
const demoSel = document.getElementById("demo");
const runDemoBtn = document.getElementById("run-demo");
const helpBtn = document.getElementById("help");
const resetBtn = document.getElementById("reset");

const term = new Terminal({
  convertEol: true,
  cursorBlink: true,
  fontFamily: '"JetBrains Mono", "Fira Code", "Cascadia Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace',
  fontSize: 14,
  lineHeight: 1.2, // com altura 1.0 alguns navegadores cortam o '_' (create_process aparecia como "create process")
  scrollback: 20000,
  theme: { background: "#0d1117", foreground: "#c9d1d9", cursor: "#58a6ff", selectionBackground: "#264f78" },
});
const fit = new FitAddon.FitAddon();
term.loadAddon(fit);
term.open(document.getElementById("terminal"));
fit.fit();

function setStatus(text, kind) {
  statusEl.textContent = text;
  statusEl.className = kind || "";
}

// ------------------------------------------------------------------ estado do editor de linha
let pyodide = null;
let session = null;
let ready = false;
let busy = false;
let mode = "cmd";       // "cmd": linha de comando | "ask": resposta a uma pergunta do comando
let secret = false;     // pergunta de senha: eco com '*'
let promptText = "";    // texto visível do prompt atual (para calcular posições)
let buf = "";
let cur = 0;
const history = JSON.parse(localStorage.getItem("simos-history") || "[]");
let histIdx = history.length;
let queue = [];         // linhas coladas de uma vez: executadas em sequência

const ESC = "\x1b[";

function promptInfo() {
  return JSON.parse(session.prompt());
}

function promptAnsi() {
  const p = promptInfo();
  if (!p.user) {
    promptText = "simos (sem sessão)> ";
    return promptText;
  }
  const sign = p.root ? "#" : "$";
  promptText = `${p.user}@simos:${p.path}${sign} `;
  const color = p.root ? "31" : "32";
  return `${ESC}1;${color}m${p.user}@simos${ESC}0m:${ESC}1;34m${p.path}${ESC}0m${sign} `;
}

function shown() {
  return secret ? "*".repeat(buf.length) : buf;
}

// Linha (logicamente única) que pode quebrar em várias linhas do terminal.
function rowOf(offset) {
  const cols = term.cols;
  return offset > 0 && offset % cols === 0 ? offset / cols - 1 : Math.floor(offset / cols);
}

let drawnCursor = 0; // posição (prompt + cursor) desenhada por último

function redraw(promptStr) {
  const cols = term.cols;
  let out = "\r";
  const up = Math.floor(drawnCursor / cols);
  if (up > 0) out += `${ESC}${up}A`;
  out += `${ESC}J` + promptStr + shown();
  const end = promptText.length + buf.length;
  const target = promptText.length + cur;
  const endRow = rowOf(end);
  const tRow = Math.floor(target / cols);
  if (target !== end) {
    if (endRow > tRow) out += `${ESC}${endRow - tRow}A`;
    out += `${ESC}${(target % cols) + 1}G`;
  }
  drawnCursor = target;
  term.write(out);
}

let currentPrompt = "";

function showPrompt(ask) {
  if (ask !== undefined) {
    promptText = ask;
    currentPrompt = ask;
  } else {
    currentPrompt = promptAnsi();
  }
  buf = "";
  cur = 0;
  drawnCursor = 0;
  term.write(currentPrompt);
  drawnCursor = promptText.length;
}

function refresh() {
  redraw(currentPrompt);
}

function writeOutput(text) {
  if (!text) return;
  term.write(text);
  if (!text.endsWith("\n")) term.write("\r\n");
}

// ------------------------------------------------------------------ execução
function persist() {
  pyodide.FS.syncfs(false, (err) => {
    if (err) console.warn("falha ao salvar a máquina no IndexedDB", err);
  });
}

function finish(result) {
  const res = JSON.parse(result);
  writeOutput(res.out);
  if (res.ask !== null) {
    mode = "ask";
    secret = !!res.secret;
    showPrompt(res.ask);
  } else {
    mode = "cmd";
    secret = false;
    persist();
    showPrompt();
  }
  busy = false;
  setStatus("Pronto", "ready");
  if (mode === "cmd" && queue.length) {
    const next = queue.shift();
    buf = next;
    cur = buf.length;
    refresh();
    submit();
    return;
  }
  while (typeAhead.length && !busy) handleKey(typeAhead.shift());
}

function execute(fn) {
  busy = true;
  setStatus("Executando…", "busy");
  // deixa o navegador desenhar antes do Python ocupar a thread principal
  setTimeout(() => {
    let result;
    try {
      result = fn();
    } catch (e) {
      result = JSON.stringify({ out: `\x1b[1;31merro do Pyodide: ${e}\x1b[0m\n`, ask: null });
      session.cancel();
    }
    finish(result);
  }, 15);
}

function submit() {
  const line = buf;
  // move o cursor para o fim da linha antes de quebrar
  cur = buf.length;
  refresh();
  term.write("\r\n");
  drawnCursor = 0;
  if (mode === "ask") {
    execute(() => session.answer(line));
    return;
  }
  if (line.trim()) {
    if (history[history.length - 1] !== line) history.push(line);
    while (history.length > 500) history.shift();
    localStorage.setItem("simos-history", JSON.stringify(history));
  }
  histIdx = history.length;
  if (!line.trim()) {
    showPrompt();
    return;
  }
  execute(() => session.run(line));
}

function runCommand(line, fn) {
  if (!ready || busy) return;
  if (mode === "ask") {
    session.cancel();
    term.write("^C\r\n");
    mode = "cmd";
    secret = false;
    showPrompt();
  }
  buf = line;
  cur = line.length;
  refresh();
  if (fn) {
    // comando disparado por botão: mesmo eco/histórico, mas chamando outra função da sessão
    term.write("\r\n");
    drawnCursor = 0;
    execute(fn);
  } else {
    submit();
  }
  term.focus();
}

function commonPrefix(items) {
  let p = items[0] || "";
  for (const s of items) while (!s.startsWith(p)) p = p.slice(0, -1);
  return p;
}

function complete() {
  const before = buf.slice(0, cur);
  const res = JSON.parse(session.complete(before));
  const items = res.items;
  if (!items.length) return;
  const typed = before.slice(res.start);
  let insert;
  if (items.length === 1) {
    insert = items[0].slice(typed.length);
    if (!items[0].endsWith("/")) insert += " ";
  } else {
    insert = commonPrefix(items).slice(typed.length);
    if (!insert) {
      // lista as opções e redesenha o prompt
      cur = buf.length;
      refresh();
      term.write("\r\n" + items.join("   ") + "\r\n");
      term.write(currentPrompt);
      drawnCursor = promptText.length;
      refresh();
      return;
    }
  }
  buf = buf.slice(0, cur) + insert + buf.slice(cur);
  cur += insert.length;
  refresh();
}

function insertText(text) {
  const clean = text.replace(/[\x00-\x1f\x7f]/g, "");
  if (!clean) return;
  buf = buf.slice(0, cur) + clean + buf.slice(cur);
  cur += clean.length;
  refresh();
}

let typeAhead = [];      // teclas digitadas enquanto um comando roda: repassadas ao terminar

term.onData((data) => {
  if (!ready) return;
  if (busy) {
    typeAhead.push(data);
    return;
  }
  handleKey(data);
});

function handleKey(data) {
  switch (data) {
    case "\r":
      submit();
      return;
    case "\x7f":
    case "\b":
      if (cur > 0) {
        buf = buf.slice(0, cur - 1) + buf.slice(cur);
        cur--;
        refresh();
      }
      return;
    case `${ESC}3~`:
      if (cur < buf.length) {
        buf = buf.slice(0, cur) + buf.slice(cur + 1);
        refresh();
      }
      return;
    case `${ESC}D`:
      if (cur > 0) { cur--; refresh(); }
      return;
    case `${ESC}C`:
      if (cur < buf.length) { cur++; refresh(); }
      return;
    case `${ESC}H`: case "\x1bOH": case "\x01":
      cur = 0; refresh();
      return;
    case `${ESC}F`: case "\x1bOF": case "\x05":
      cur = buf.length; refresh();
      return;
    case `${ESC}A`:
      if (mode === "cmd" && histIdx > 0) {
        histIdx--;
        buf = history[histIdx];
        cur = buf.length;
        refresh();
      }
      return;
    case `${ESC}B`:
      if (mode === "cmd" && histIdx < history.length) {
        histIdx++;
        buf = histIdx < history.length ? history[histIdx] : "";
        cur = buf.length;
        refresh();
      }
      return;
    case "\x15": // Ctrl+U
      buf = buf.slice(cur);
      cur = 0;
      refresh();
      return;
    case "\x03": // Ctrl+C
      cur = buf.length;
      refresh();
      term.write("^C\r\n");
      if (mode === "ask") session.cancel();
      mode = "cmd";
      secret = false;
      queue = [];
      showPrompt();
      return;
    case "\x0c": // Ctrl+L
      if (mode === "cmd") runCommand("clear");
      return;
    case "\t":
      if (mode === "cmd") complete();
      return;
  }
  if (data.startsWith("\x1b")) return; // outras teclas especiais
  // texto digitado ou colado; várias linhas viram uma fila de comandos
  const lines = data.replace(/\r\n/g, "\n").replace(/\r/g, "\n").split("\n");
  insertText(lines[0]);
  if (lines.length > 1) {
    queue.push(...lines.slice(1).filter((l, i, a) => l.trim() || i < a.length - 1));
    submit();
  }
}

// ------------------------------------------------------------------ redimensionamento
// observa o contêiner (e não só a janela): o cabeçalho pode quebrar em duas linhas e mudar a altura útil
let resizeTimer = null;
new ResizeObserver(() => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    fit.fit();
    if (session) session.resize(term.cols);
  }, 80);
}).observe(document.querySelector("main"));

// ------------------------------------------------------------------ botões
runDemoBtn.addEventListener("click", () => {
  const file = demoSel.value;
  if (file) runCommand(`source demos/${file}`, () => session.demo(file));
});
helpBtn.addEventListener("click", () => runCommand("help"));
resetBtn.addEventListener("click", () => {
  if (!confirm("Apagar a máquina salva neste navegador (discos, usuários e arquivos) e criar uma nova?")) return;
  try { pyodide.FS.unlink(IMAGE); } catch (e) { /* já não existia */ }
  localStorage.removeItem("simos-history");
  pyodide.FS.syncfs(false, () => location.reload());
});

// ------------------------------------------------------------------ inicialização
async function boot() {
  term.writeln("\x1b[1;36mSimOS\x1b[0m — Simulador de Sistema Operacional Modular");
  term.writeln("\x1b[2mCarregando o Python 3 em WebAssembly (Pyodide). Na primeira visita isso leva alguns segundos…\x1b[0m");
  try {
    setStatus("Baixando o Pyodide…", "busy");
    pyodide = await loadPyodide();
    setStatus("Instalando rich e OpenSSL…", "busy");
    await pyodide.loadPackage(["rich", "hashlib"]); // hashlib: PBKDF2 do OpenSSL (senhas e chaves)
    setStatus("Baixando o código do SimOS…", "busy");
    const [zip, demos] = await Promise.all([
      fetch("simos.zip").then((r) => { if (!r.ok) throw new Error(`simos.zip: HTTP ${r.status}`); return r.arrayBuffer(); }),
      fetch("demos.json").then((r) => r.json()),
    ]);
    pyodide.FS.mkdirTree(APP_DIR);
    pyodide.unpackArchive(zip, "zip", { extractDir: APP_DIR });

    // disco "persistente": a imagem da máquina fica no IndexedDB do navegador
    pyodide.FS.mkdirTree("/persist");
    pyodide.FS.mount(pyodide.FS.filesystems.IDBFS, {}, "/persist");
    await new Promise((resolve) => pyodide.FS.syncfs(true, (err) => { if (err) console.warn(err); resolve(); }));

    setStatus("Ligando a máquina…", "busy");
    pyodide.runPython(`
import os, sys
os.chdir(${JSON.stringify(APP_DIR)})
sys.path.insert(0, ${JSON.stringify(APP_DIR)})
from webapp import WebSession
`);
    const WebSession = pyodide.globals.get("WebSession");
    session = WebSession(IMAGE, term.cols);
    term.write("\r\n");
    writeOutput(session.output());
    persist();

    demoSel.innerHTML = "";
    for (const d of demos) {
      const opt = document.createElement("option");
      opt.value = d.file;
      opt.textContent = d.label;
      opt.title = d.title;
      demoSel.appendChild(opt);
    }
    for (const el of [demoSel, runDemoBtn, helpBtn, resetBtn]) el.disabled = false;

    ready = true;
    setStatus("Pronto", "ready");
    showPrompt();
    term.focus();
  } catch (e) {
    console.error(e);
    setStatus("Falha ao carregar", "error");
    term.writeln(`\r\n\x1b[1;31mNão foi possível iniciar o simulador: ${e}\x1b[0m`);
    term.writeln("Verifique a conexão (o Pyodide vem de cdn.jsdelivr.net) e recarregue a página.");
  }
}

boot();
