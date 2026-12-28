/* 実際に配布するHTMLの録音開始と状態選択を回帰検証する。 */
const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const html = fs.readFileSync(path.join(__dirname, "../../src/argos/services/dashboard/static/dashboard.html"), "utf8");

/** 配布HTMLの状態選択式を、同じ評価環境で検証する。 */
function displayCode(inFlightTextSlots, statusCode = "thinking", currentAgentSlotBusy = false) {
  const context = {browserStatusCode:"", currentAgentSlotBusy, state:{status:{code:statusCode, label:"考え中"}},
    inFlightTextSlots, currentAgentSlotKey:"current", isSlotTurnInFlight:() => false,
    statusFor:code => ({code, label:code})};
  vm.createContext(context);
  const begin = html.indexOf("const displayStatus = browserStatusCode");
  const end = html.indexOf("status.dataset.code", begin);
  vm.runInContext(html.slice(begin, end), context);
  return vm.runInContext("displayStatus.code", context);
}

/** 配布HTMLのブラウザ側の状態（録音・処理・再生・アプリのPTT）を、同じ評価環境で選ぶ。 */
function browserCode(voiceState, hostPttRecording) {
  const context = {voiceState, hostPttRecording};
  vm.createContext(context);
  const begin = html.indexOf("const browserStatusCode =");
  const end = html.indexOf("const displayStatus = browserStatusCode", begin);
  vm.runInContext(html.slice(begin, end), context);
  return vm.runInContext("browserStatusCode || null", context);
}

test("アプリのPTTで録音している間は、母艦の返事を待たずに録音中の枠を出す", () => {
  assert.equal(browserCode("idle", true), "listening");
  assert.equal(browserCode("idle", false), null);
  assert.equal(browserCode("playing", true), "speaking", "ブラウザ自身の状態を優先する");
});

test("録音非対応ならエラーだけを出し、再生音声を取り消さない", async () => {
  let cancelled = 0;
  let errorMessage = "";
  const context = {currentAgentSlotKey:"claude\u0000試験", navigator:{}, window:{},
    slotAudio:{cancel() {cancelled += 1;}}, setTextComposerError(message) {errorMessage = message;}};
  vm.createContext(context);
  const begin = html.indexOf("async function startVoiceRecording(");
  const end = html.indexOf("function stopVoiceStream(", begin);
  vm.runInContext(html.slice(begin, end), context);
  await vm.runInContext("startVoiceRecording()", context);
  assert.equal(cancelled, 0);
  assert.match(errorMessage, /音声録音に対応していない/);
});

test("ブラウザ外で開始した処理のサーバーthinkingを隠さない", () => {
  assert.equal(displayCode(new Map()), "thinking");
});

test("別ブラウザスロットの実行中を現在スロットのthinkingへ流用しない", () => {
  assert.equal(displayCode(new Map([["other", 1]])), "ready");
});

test("PTT後の処理中はサーバーのspeakingを待機中へ変えない", () => {
  assert.equal(displayCode(new Map(), "speaking", true), "speaking");
  assert.equal(displayCode(new Map(), "ready", true), "thinking");
  assert.equal(displayCode(new Map(), "speaking", false), "ready");
});

/** 配布HTMLの停止・送信・状態同期を録音済みデータで実行する。 */
function recordingContext(hasAudio = true) {
  let stopped;
  let finishResponse;
  const inFlight = new Set();
  const timers = [];
  const context = {Blob, URLSearchParams, console, dashboardToken:"", pttReleasePending:false,
    speakingGapMs:500, speakingGapTimer:0, latestState:null, render() {}, statusLabels:{},
    setTimeout:callback => timers.push(callback), clearTimeout() {},
    voiceState:"recording", voicePlaybackState:"idle", voiceOperationSequence:1,
    voiceRecorderOperation:1, voiceRecorderPlaybackGeneration:0,
    voiceSlotKey:"claude\u0000試験", currentAgentSlotKey:"claude\u0000試験",
    voiceChunks:hasAudio ? [new Blob(["audio"])] : [],
    voiceRecorder:{state:"recording", mimeType:"audio/webm",
      addEventListener(_name, callback) {stopped = callback;}, stop() {this.state = "inactive"; stopped();}},
    stopVoiceStream() {}, setTextComposerError() {},
    setVoiceState(state) {context.voiceState = state;},
    beginSlotTurn:key => inFlight.add(key), finishSlotTurn:key => inFlight.delete(key),
    isSlotTurnInFlight:key => inFlight.has(key),
    fetch:async () => ({ok:true, body:{}}),
    consumeVoiceTurnEvents:() => new Promise(resolve => {finishResponse = resolve;}),
  };
  vm.createContext(context);
  const stopBegin = html.indexOf("async function stopVoiceRecording(");
  const stopEnd = html.indexOf("async function consumeVoiceTurnEvents(", stopBegin);
  const syncBegin = html.indexOf("function syncVoiceState(");
  const syncEnd = html.indexOf("function cancelBrowserAudio(", syncBegin);
  vm.runInContext(html.slice(stopBegin, stopEnd) + html.slice(syncBegin, syncEnd), context);
  return {context, finish:() => finishResponse(), timers};
}

test("録音停止で処理中へ移り、回答再生と完了後も録音中に戻らない", async () => {
  const {context, finish} = recordingContext();
  const pending = vm.runInContext("stopVoiceRecording()", context);
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(context.voiceRecorder, null);
  assert.equal(context.voiceState, "processing");
  context.voicePlaybackState = "playing";
  vm.runInContext("syncVoiceState()", context);
  assert.equal(context.voiceState, "playing");
  finish(); await pending;
  context.voicePlaybackState = "idle";
  vm.runInContext("syncVoiceState()", context);
  assert.equal(context.voiceState, "idle");
});

test("録音データが空でも録音中を解除する", async () => {
  const {context} = recordingContext(false);
  await vm.runInContext("stopVoiceRecording()", context);
  assert.equal(context.voiceState, "idle");
});

test("文と文の間は少し待ってから考え中へ戻し、次の文が来れば読み上げ中のままにする", async () => {
  const {context, finish, timers} = recordingContext();
  const pending = vm.runInContext("stopVoiceRecording()", context);
  await new Promise(resolve => setImmediate(resolve));
  context.voicePlaybackState = "playing";
  vm.runInContext("syncVoiceState()", context);
  context.voicePlaybackState = "idle";
  vm.runInContext("syncVoiceState()", context);
  assert.equal(context.voiceState, "playing", "すぐには考え中へ戻さない");
  vm.runInContext("syncVoiceState()", context);
  assert.equal(timers.length, 1, "待っている間は待ち時間を延ばさない");
  timers.shift()();
  assert.equal(context.voiceState, "processing", "次の文が来なければ考え中へ戻す");
  context.voicePlaybackState = "playing";
  vm.runInContext("syncVoiceState()", context);
  context.voicePlaybackState = "idle";
  vm.runInContext("syncVoiceState()", context);
  context.voicePlaybackState = "playing";
  context.speakingGapTimer = 0;
  vm.runInContext("finishSpeakingGap()", context);
  assert.equal(context.voiceState, "playing", "次の文が来ていれば読み上げ中のまま");
  finish(); await pending;
});

test("画面でスロットを選ぶと、未読応答を受け取り、選んだスロットの音声として自分で鳴らす", async () => {
  const requests = [];
  const consumed = [];
  const selected = [];
  const context = {dashboardToken:"tok", JSON,
    slotAudio:{generation:3, select:key => selected.push(key)},
    fetch:async (url, options) => { requests.push({url, options}); return {ok:true, body:"stream"}; },
    consumeVoiceTurnEvents:async (body, generation, key) => consumed.push({body, generation, key}),
    refresh:async () => {},
  };
  vm.createContext(context);
  const begin = html.indexOf("async function selectAgentSlot(");
  const end = html.indexOf("function setSlotMenuOpen(", begin);
  vm.runInContext(html.slice(begin, end), context);

  await vm.runInContext('selectAgentSlot("Claude", "claude")', context);

  assert.equal(requests[0].url, "/api/terminal/slots/select");
  assert.deepEqual(JSON.parse(requests[0].options.body), {name:"Claude", provider:"claude", receive_unread:true});
  assert.match(requests[0].options.headers.Accept, /text\/event-stream/);
  assert.deepEqual(selected, ["claude\u0000Claude"]);
  assert.deepEqual(consumed, [{body:"stream", generation:3, key:"claude\u0000Claude"}]);
});

/** 配布HTMLの声の送信を動かし、送った要求のURLを返す。応答は失敗にして、読み取りへは進ませない。 */
async function voiceTurnUrl(...inputMode) {
  const urls = [];
  const context = {URLSearchParams, Error, dashboardToken:"", inputMode,
    beginSlotTurn() {}, endSlotTurn() {}, syncVoiceState() {}, setTextComposerError() {}, console:{warn() {}, error() {}},
    describeTurnResponseError:async () => "失敗", fetch:async url => {urls.push(url); return {ok:false};}};
  vm.createContext(context);
  const begin = html.indexOf("async function sendVoiceTurn(");
  const end = html.indexOf("if (!response.ok)", begin);
  vm.runInContext(`${html.slice(begin, end)} } finally {} }`, context);
  await vm.runInContext('sendVoiceTurn({type:"audio/webm"}, "claude\\u0000試験", 1, 1, ...inputMode)', context);
  return new URL(urls[0], "http://argos.test");
}

test("画面の声は、スロットを添えて ARGOS への話しかけとして送る", async () => {
  const query = (await voiceTurnUrl()).searchParams;
  assert.equal(query.get("input_mode"), "assist");
  assert.equal(query.get("name"), "試験");
  assert.equal(query.get("provider"), "claude");
  assert.equal((await voiceTurnUrl("observe")).searchParams.get("input_mode"), "observe");
});

test("話しかけてスロットが切り替わったら、続く声を切り替え先のスロットの音声として鳴らす", async () => {
  const queued = [];
  const context = {TextDecoder, Uint8Array, JSON, muted:false,
    slotAudio:{enqueue:(key, source) => queued.push([key, source.data])}};
  vm.createContext(context);
  const begin = html.indexOf("async function consumeVoiceTurnEvents(");
  const end = html.indexOf("function queueVoiceAudioUrl(", begin);
  vm.runInContext(html.slice(begin, end), context);
  const events = [{event:"audio", data:"A"}, {event:"slot", current:{name:"Codex", provider:"codex"}}, {event:"audio", data:"B"}];
  context.body = new Blob(events.map(event => `data: ${JSON.stringify(event)}\n\n`)).stream();
  await vm.runInContext('consumeVoiceTurnEvents(body, 1, "claude\u0000Claude")', context);
  assert.deepEqual(queued, [["claude\u0000Claude", "A"], ["codex\u0000Codex", "B"]]);
});
