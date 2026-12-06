#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, io, os, re

MARK = "<!--TTS-->"

CSS = """
.tts-wrap{position:fixed;left:0;right:0;bottom:0;z-index:65;display:flex;justify-content:center;
  padding:0 12px calc(12px + env(safe-area-inset-bottom));pointer-events:none}
.tts{pointer-events:auto;position:relative;display:flex;align-items:center;gap:4px;
  background:rgba(32,36,42,.96);-webkit-backdrop-filter:blur(14px);backdrop-filter:blur(14px);
  border:1px solid #333a43;border-radius:22px;padding:6px 8px;overflow:hidden;
  box-shadow:0 6px 24px rgba(0,0,0,.45);max-width:100%}
.tts .prog{position:absolute;left:0;top:0;height:2px;width:0;background:#e0a458;
  transition:width .25s linear}
.tts button{border:0;background:transparent;color:#c8cfd7;font-family:inherit;font-size:calc(var(--fs)*0.7059);
  padding:7px 8px;border-radius:14px;cursor:pointer;white-space:nowrap;line-height:1}
.tts button:active{background:rgba(255,255,255,.09)}
.tts .main{background:#2b3138;color:#e9ecef;font-weight:500;min-width:50px;font-size:calc(var(--fs)*0.7353)}
.tts .main.on{background:#e0a458;color:#131518}
.tts .rate{font-variant-numeric:tabular-nums;color:#9aa3ad;min-width:38px;font-size:calc(var(--fs)*0.6765);padding:7px 6px}
.tts .pos{color:#79828d;font-size:calc(var(--fs)*0.6471);font-variant-numeric:tabular-nums;min-width:34px;
  text-align:center;letter-spacing:.02em}
.tts .x{color:#79828d;font-size:calc(var(--fs)*0.6765);padding:7px 7px}
.tts .hidden{display:none}
p.zh.reading{background:rgba(95,201,193,.17);border-left:3px solid #5fc9c1!important;border-radius:0 8px 8px 0}
@media (max-width:430px){
  .tts{gap:2px;padding:5px 6px}
  .tts button{font-size:calc(var(--fs)*0.6471);padding:7px 5px}
  .tts .main{min-width:44px;font-size:calc(var(--fs)*0.6765)}
  .tts .pos{min-width:28px;font-size:calc(var(--fs)*0.6176)}
  .tts .rate{min-width:30px;font-size:calc(var(--fs)*0.6471)}
}
p.zh.reading::after{content:"";display:inline-block;width:7px;height:7px;margin-left:5px;
  border-radius:50%;background:#5fc9c1;vertical-align:middle;animation:blip 1.1s ease-in-out infinite}
@keyframes blip{0%,100%{opacity:.25}50%{opacity:1}}
"""

HTML = """
<div class="tts-wrap">
  <div class="tts" id="ttsBox">
    <i class="prog" id="ttsProg"></i>
    <button class="main" id="ttsMain">朗读</button>
    <button id="ttsPrev" class="hidden">上一段</button>
    <span id="ttsPos" class="pos hidden">1/1</span>
    <button id="ttsNext" class="hidden">下一段</button>
    <button id="ttsRate" class="rate hidden">1×</button>
    <button id="ttsStop" class="x hidden">停止</button>
  </div>
</div>
"""

JS = r"""
(function(){
  if(!('speechSynthesis' in window)) return;
  var ps = [].slice.call(document.querySelectorAll('p.zh'));
  if(!ps.length) return;

  var chunks = [];
  ps.forEach(function(p, i){
    var t = (p.textContent || '').replace(/\s+/g, ' ').trim();
    if(!t) return;
    var arr = t.match(/[^。！？；!?;]+[。！？；!?;]?/g) || [t];
    arr.forEach(function(s){ s = s.trim(); if(s) chunks.push({t: s, p: i}); });
  });
  if(!chunks.length) return;

  var pIdx = [], pStart = {};
  chunks.forEach(function(c, i){
    if(!(c.p in pStart)){ pStart[c.p] = i; pIdx.push(c.p); }
  });

  var bMain = document.getElementById('ttsMain'),
      bPrev = document.getElementById('ttsPrev'),
      bNext = document.getElementById('ttsNext'),
      bRate = document.getElementById('ttsRate'),
      bStop = document.getElementById('ttsStop'),
      elPos = document.getElementById('ttsPos'),
      elBar = document.getElementById('ttsProg');

  var RATES = [0.75, 1, 1.25, 1.5, 1.75, 2, 2.5, 3];
  var idx = 0, running = false, paused = false, stopping = false,
      rate = 1, voice = null, curP = -1;

  function fmtRate(r){ return (r % 1 === 0 ? r : String(r)) + '×'; }

  function pickVoice(){
    var vs = speechSynthesis.getVoices() || [];
    for(var i = 0; i < vs.length; i++){
      if(/^zh([-_]|$)/i.test(vs[i].lang)){ voice = vs[i]; return; }
    }
    voice = null;
  }
  pickVoice();
  if('onvoiceschanged' in speechSynthesis){
    speechSynthesis.onvoiceschanged = function(){ if(!voice) pickVoice(); };
  }

  function posLabel(pi){
    var k = pIdx.indexOf(pi);
    return (k < 0 ? 1 : k + 1) + '/' + pIdx.length;
  }

  function progress(){
    if(!running){ elBar.style.width = '0'; return; }
    elBar.style.width = ((idx + 1) / chunks.length * 100) + '%';
  }

  function highlight(pi){
    if(pi === curP) return;
    if(curP >= 0 && ps[curP]) ps[curP].classList.remove('reading');
    curP = pi;
    if(pi >= 0 && ps[pi]){
      ps[pi].classList.add('reading');
      elPos.textContent = posLabel(pi);
      var r = ps[pi].getBoundingClientRect();
      if(r.top < 90 || r.bottom > window.innerHeight - 160){
        try{ ps[pi].scrollIntoView({block: 'center', behavior: 'smooth'}); }
        catch(e){ ps[pi].scrollIntoView(); }
      }
    }
    progress();
  }

  function speakCurrent(){
    if(idx >= chunks.length){ finish(); return; }
    var c = chunks[idx];
    highlight(c.p);
    var u = new SpeechSynthesisUtterance(c.t);
    u.lang = 'zh-CN';
    u.rate = Math.min(3, Math.max(0.5, rate));
    u.pitch = 1;
    if(voice) u.voice = voice;
    u.onend = function(){
      if(stopping || paused) return;
      idx++; speakCurrent();
    };
    u.onerror = function(){
      if(stopping || paused) return;
      idx++; speakCurrent();
    };
    speechSynthesis.speak(u);
  }

  function setUI(){
    if(!running){
      bMain.textContent = '朗读';
      bMain.classList.remove('on');
      [bPrev, bNext, bRate, bStop, elPos].forEach(function(e){ e.classList.add('hidden'); });
      elBar.style.width = '0';
    } else {
      bMain.textContent = paused ? '继续' : '暂停';
      bMain.classList.add('on');
      [bPrev, bNext, bRate, bStop, elPos].forEach(function(e){ e.classList.remove('hidden'); });
      bRate.textContent = fmtRate(rate);
      elPos.textContent = posLabel(chunks[Math.min(idx, chunks.length - 1)].p);
    }
  }

  function start(fromIdx){
    stopping = false; paused = false; running = true;
    if(typeof fromIdx === 'number') idx = Math.max(0, Math.min(chunks.length - 1, fromIdx));
    speechSynthesis.cancel();
    setUI();
    speakCurrent();
  }

  function finish(){
    running = false; paused = false; stopping = false;
    highlight(-1);
    setUI();
  }

  function jump(dir){
    if(!running) return;
    var cur = chunks[Math.min(idx, chunks.length - 1)].p;
    var k = pIdx.indexOf(cur);
    var nk = k + dir;
    if(nk < 0) nk = 0;
    if(nk >= pIdx.length){ if(dir > 0) finish(); return; }
    start(pStart[pIdx[nk]]);
  }

  bMain.addEventListener('click', function(){
    if(!running){ start(0); return; }
    if(paused){ paused = false; speechSynthesis.resume(); setUI(); }
    else { paused = true; speechSynthesis.pause(); setUI(); }
  });

  bPrev.addEventListener('click', function(){ jump(-1); });
  bNext.addEventListener('click', function(){ jump(1); });

  bRate.addEventListener('click', function(){
    var i = RATES.indexOf(rate);
    rate = RATES[(i + 1) % RATES.length];
    bRate.textContent = fmtRate(rate);
    if(running && !paused) start(idx);
  });

  bStop.addEventListener('click', function(){
    stopping = true;
    speechSynthesis.cancel();
    finish();
  });

  window.addEventListener('beforeunload', function(){ speechSynthesis.cancel(); });
  setUI();
})();
"""

BLOCK = MARK + "<style>%s</style>" % CSS + HTML + "<script>%s</script>" % JS

def inject(path, force=False):
    src = io.open(path, encoding="utf-8").read()
    if MARK in src:
        if not force:
            print("skip:", os.path.basename(path)); return
        src = re.sub(re.escape(MARK) + r".*?(?=\n</body>)", "", src, flags=re.S)
    src = src.replace("</body>", BLOCK + "\n</body>")
    io.open(path, "w", encoding="utf-8").write(src)
    print("injected:", os.path.basename(path), len(src.encode()), "bytes")

if __name__ == "__main__":
    force = "--force" in sys.argv
    for p in [a for a in sys.argv[1:] if not a.startswith("--")]:
        inject(p, force)
