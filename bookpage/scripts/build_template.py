#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
书籍章节 → 手机暗色阅读页 构建模板

用法：
  1. 改 META（标题）、T（术语表）、SECTIONS（内容）
  2. 插图放 FIG 目录，SECTIONS 里写文件名
  3. python3 build_template.py
  4. python3 add_tts.py --force <输出文件>     # 可选，加朗读

三条硬规矩（踩过坑，别改）：
  - 模板用 {{TOKEN}} 占位，不用 % 格式化（正文里的 % 会炸）
  - 术语在正文写 [[key|显示文字]]
  - 插图 SVG 按 viewBox 340 宽设计，否则手机上字会被缩到看不清

内容分三类，视觉上必须分开：
  原文/译文  → paras 里写 (en, zh) 元组   衬线英文 + 带竖线的中文
  编者说明   → ed="..."                  青色卡片 + "编者" 标签
  编者注     → notes                    琥珀色可折叠卡
"""
import base64, os, re, html, json

META = dict(
    out="/tmp/demo.html",
    kicker="CHAPTER ONE · INTRODUCTION",
    cn="示例章节",
    en="Example chapter",
    sub="Book Title, Publisher, Year · pp. 1–10",
    lede="一句话说清这一章要解决什么问题。",
    guide_title="读之前，先记住三句话",
    guide=[
        ("第一条", "用一句话讲清核心概念，别抄原文。"),
        ("第二条", "把最容易误解的地方先点破。"),
        ("第三条", "告诉读者读完能干什么。"),
    ],
    takeaway=["要点一，一句话。", "要点二，一句话。"],
    source="原文：Author, <i>Book Title</i>, Publisher, Year, Chapter X, pp. 1–10。"
           "英文为原文转录，中文为译文；青色“编者说明”与插图、回顾、术语表均为编者添加。",
)

FIG = "/tmp/figs"

T = {
    "esa": ("electrically small antenna (ESA)", "电小天线",
            "尺寸远小于波长的天线。判据是相对波长，不是绝对尺寸。"),
    "q": ("quality factor (Q)", "品质因数",
          "2π ×（储能 / 每周期损耗能量）。Q 越高带宽越窄。"),
}

SECTIONS = [
    dict(num="1.1", cn="小节标题", en="Section title",
         paras=[
             ("English original paragraph. This slot is for the book's words only — "
              "never paraphrase here.",
              "中文译文，逐段对应。术语这样标：[[esa|电小天线]]，渲染后变成可点按钮。"),
             ("Second original paragraph.",
              "第二段译文。编者自己的解读一律放下面的青色卡片，不要混进译文。"),
         ],
         ed="这里写你补充的解读、类比、工程经验。它和上面的译文视觉上必须分开，"
            "读者要能判断哪句是书里说的、哪句是你加的。",
         formulas=[
             ("1.1", "Q = 1/(ka)³", "这行在说什么：符号含义、为什么这么定义、物理意义。"),
         ],
         figs=[],
         notes=[("这里容易卡住的地方", "为什么卡，怎么绕过去。<b>关键结论加粗。</b>")]),
    dict(num="", cn="续小节（不显示编号）", en="Continued",
         paras=["num 留空时显示「续」徽标。单字符串段落直接按中文渲染。"],
         formulas=[], figs=[], notes=[]),
]

# ---------------------------------------------------------------- 构建

def b64(name):
    with open(os.path.join(FIG, name), "rb") as f:
        return "data:image/png;base64," + base64.b64encode(f.read()).decode()

def termify(text):
    def rep(m):
        k, disp = m.group(1), m.group(2)
        if k not in T:
            raise KeyError("术语 %r 未在 T 中定义" % k)
        return '<button class="term" data-k="%s">%s</button>' % (k, html.escape(disp, quote=False))
    return re.sub(r"\[\[([a-z0-9]+)\|([^\]]+)\]\]", rep, text)

def pair_html(en, zh):
    return ('<div class="pair"><span class="pl">原文 / 译文</span>'
            '<p class="en">%s</p><p class="zh">%s</p></div>' % (en, termify(zh)))

def ed_html(text):
    return '<div class="ed"><span class="edtag">编者说明</span>%s</div>' % text

def fig_html(items):
    out = []
    for name, cap, note in items or []:
        out.append('<figure><img src="%s" alt="%s" loading="lazy">'
                   '<figcaption><b>%s</b><span>%s</span></figcaption></figure>'
                   % (b64(name), html.escape(cap), cap, note))
    return "".join(out)

def fml_html(items):
    if not items: return ""
    out = ['<div class="fmls">']
    for num, eq, ex in items:
        out.append('<div class="fml"><div class="fh"><span class="fn">式 (%s)</span>'
                   '<code>%s</code></div><p>%s</p></div>' % (num, eq, ex))
    out.append("</div>")
    return "".join(out)

def note_html(items):
    if not items: return ""
    out = ['<div class="notes">']
    for i, (t, b) in enumerate(items):
        out.append('<details class="note"%s><summary><span class="nt">注</span>%s</summary>'
                   '<div class="nb">%s</div></details>' % (" open" if i == 0 else "", t, b))
    out.append("</div>")
    return "".join(out)

def sec_html(s, i=0):
    ps = []
    for p in s["paras"]:
        ps.append(pair_html(*p) if isinstance(p, (list, tuple)) else
                  '<p class="zh">%s</p>' % termify(p))
    badge = ('<span class="sn">%s</span>' % s["num"]) if s["num"] else '<span class="sn sn-x">续</span>'
    sid = "s" + (s["num"].replace(".", "-") if s["num"] else "x%d" % i)
    return ('<section class="sec" id="%s"><div class="sh">%s<h2>%s</h2><span class="se">%s</span></div>'
            '%s%s%s%s%s</section>'
            % (sid, badge, s["cn"], s["en"], "".join(ps), fml_html(s["formulas"]),
               fig_html(s["figs"]), ed_html(s["ed"]) if s.get("ed") else "",
               note_html(s["notes"])))

CSS = """
*{box-sizing:border-box;-webkit-tap-highlight-color:transparent}
:root{--bg:#131518;--bg2:#1a1d22;--card:#20242a;--line:#2c323a;
  --fg:#e9ecef;--fg2:#aab2bc;--fg3:#79828d;--ac:#e0a458;--ac2:#5fc9c1;--fs:17px}
html{-webkit-text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--fg);font-size:var(--fs);line-height:1.75;
  font-family:-apple-system,BlinkMacSystemFont,"PingFang SC","Noto Sans SC","Microsoft YaHei",sans-serif;
  padding-bottom:calc(76px + env(safe-area-inset-bottom))}
.prog{position:fixed;top:0;left:0;right:0;height:2px;z-index:60}
.prog i{display:block;height:100%;width:0;background:var(--ac)}
header{position:sticky;top:0;z-index:50;background:rgba(19,21,24,.93);
  -webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);
  border-bottom:1px solid var(--line);display:flex;align-items:center;gap:10px;padding:10px 14px}
.hd-l{flex:1;min-width:100px}
.hd-t{font-size:calc(var(--fs)*0.8235);font-weight:600}
.hd-s{font-size:calc(var(--fs)*0.6471);color:var(--fg3);margin-top:1px}
#fs{border:1px solid var(--line);background:transparent;color:var(--fg2);font-size:calc(var(--fs)*0.7059);
  padding:6px 9px;border-radius:7px;font-family:inherit;cursor:pointer}
main{max-width:720px;margin:0 auto;padding:0 16px}
.hero{padding:28px 0 20px;border-bottom:1px solid var(--line)}
.kicker{font-size:calc(var(--fs)*0.6471);letter-spacing:.16em;color:var(--ac);margin-bottom:10px}
h1{font-size:calc(var(--fs)*1.5294);margin:0 0 6px;font-weight:600;line-height:1.3}
h1 span{display:block;font-size:calc(var(--fs)*0.7647);color:var(--fg3);font-weight:400;margin-top:6px}
.lede{font-size:calc(var(--fs)*0.8235);color:var(--fg2);margin:14px 0 0;line-height:1.8}
.guide{margin-top:18px;background:var(--bg2);border:1px solid var(--line);border-radius:12px;padding:14px 16px}
.guide h3{font-size:calc(var(--fs)*0.7059);letter-spacing:.1em;color:var(--ac);margin:0 0 10px;font-weight:600}
.guide li{font-size:calc(var(--fs)*0.7941);color:var(--fg2);margin-bottom:8px;line-height:1.75}
.guide ul{margin:0;padding-left:18px}
.guide b{color:var(--fg)}
.sec{padding:26px 0;border-bottom:1px solid var(--line)}
.sh{margin-bottom:14px}
.sn{display:inline-block;font-size:calc(var(--fs)*0.6471);letter-spacing:.1em;color:#131518;background:var(--ac);
  padding:2px 7px;border-radius:4px;font-weight:600;margin-bottom:8px}
.sn-x{background:var(--bg2);color:var(--fg3);border:1px solid var(--line)}
h2{font-size:calc(var(--fs)*1.1176);margin:0;font-weight:600;line-height:1.4}
.se{display:block;font-size:calc(var(--fs)*0.6765);color:var(--fg3);margin-top:3px;font-style:italic}
.pair{position:relative;margin:0 0 18px;padding-top:14px;border-top:1px solid rgba(44,50,58,.7)}
.pair .pl{position:absolute;top:0;right:0;font-size:calc(var(--fs)*0.5294);letter-spacing:.08em;color:#7b8590}
p.en{margin:0 0 10px;font-family:Georgia,"Times New Roman","Songti SC",serif;
  font-size:calc(var(--fs) - 1.5px);line-height:1.85;color:#dbe1e7}
p.en sub{font-size:.72em}
p.zh{margin:0 0 13px;padding-left:11px;border-left:2px solid var(--line);
  font-size:calc(var(--fs) - 1px);line-height:1.95;color:var(--fg2)}
p.zh b{color:var(--fg);font-weight:600}
p.zh sub{font-size:.72em}
.term{display:inline;border:0;background:transparent;padding:0;margin:0;font:inherit;
  color:var(--ac2);border-bottom:1px dashed rgba(95,201,193,.5);cursor:pointer;line-height:inherit;text-align:left}
.term:active{background:rgba(95,201,193,.14)}
.ed{position:relative;margin:18px 0;padding:14px 14px 12px;background:rgba(95,201,193,.07);
  border:1px solid rgba(95,201,193,.25);border-radius:10px;font-size:calc(var(--fs)*0.7647);line-height:1.9;color:var(--fg2)}
.edtag{display:inline-block;font-size:calc(var(--fs)*0.5882);letter-spacing:.08em;color:#0f1418;background:var(--ac2);
  border-radius:4px;padding:1px 6px;margin-right:8px;font-weight:600;vertical-align:2px}
.ed b{color:var(--fg)}
.fmls{margin:16px 0 6px;display:flex;flex-direction:column;gap:9px}
.fml{background:var(--bg2);border:1px solid var(--line);border-radius:10px;padding:11px 13px}
.fh{display:flex;align-items:baseline;gap:9px;flex-wrap:wrap;margin-bottom:7px}
.fn{flex:0 0 auto;font-size:calc(var(--fs)*0.6176);color:var(--fg3);letter-spacing:.04em}
.fml code{font-family:ui-monospace,SFMono-Regular,Menlo,monospace;font-size:calc(var(--fs)*0.7941);
  color:var(--ac);line-height:1.7;word-break:break-word}
.fml p{margin:0;font-size:calc(var(--fs)*0.7353);line-height:1.85;color:var(--fg2)}
.fml p b{color:var(--fg)}
figure{margin:18px 0 0}
figure img{display:block;width:100%;height:auto;border-radius:10px;background:#f4f2ee;padding:10px 8px}
.figrow{display:flex;gap:10px;margin:16px 0 0}
.figrow figure{flex:1 1 0;margin:0;min-width:0}
@media (max-width:560px){.figrow{flex-direction:column;gap:2px}}
.figrow figure img{padding:6px 4px}
.figrow figcaption{font-size:calc(var(--fs)*0.6471)}
figcaption{font-size:calc(var(--fs)*0.7059);color:var(--fg3);line-height:1.7;margin-top:8px}
figcaption>b{display:block;color:var(--fg2);font-weight:500;margin-bottom:2px}
.notes{margin-top:16px;display:flex;flex-direction:column;gap:8px}
.note{background:var(--bg2);border:1px solid var(--line);border-left:2px solid var(--ac);
  border-radius:0 9px 9px 0;overflow:hidden}
.note summary{list-style:none;cursor:pointer;padding:10px 12px;font-size:calc(var(--fs)*0.7647);color:var(--fg2);
  display:flex;gap:8px;align-items:flex-start;line-height:1.55}
.note summary::-webkit-details-marker{display:none}
.nt{flex:0 0 auto;font-size:calc(var(--fs)*0.5882);color:#131518;background:var(--ac);border-radius:4px;
  padding:1px 5px;margin-top:2px;font-weight:600}
.nb{padding:0 12px 12px;font-size:calc(var(--fs)*0.7647);line-height:1.85;color:var(--fg2)}
.nb b{color:var(--fg);font-weight:600}
.legend{margin-top:16px;background:var(--bg2);border:1px solid var(--line);border-radius:12px;
  padding:13px 15px;display:flex;flex-direction:column;gap:9px}
.lg{font-size:calc(var(--fs)*0.7353);line-height:1.75;color:var(--fg3)}
.lg b{color:var(--fg2)}
.sw{display:inline-block;font-size:calc(var(--fs)*0.5882);padding:1px 7px;border-radius:4px;margin-right:7px;
  vertical-align:1px;font-weight:600;letter-spacing:.04em;white-space:nowrap}
.sw-en{background:#2a3038;color:#dbe1e7;font-family:Georgia,serif;font-weight:400}
.sw-ed{background:var(--ac2);color:#0f1418}
.sw-nt{background:var(--ac);color:#131518}
.end{padding:28px 0 40px}
.end h2{font-size:calc(var(--fs)*0.8824);margin:0 0 14px;font-weight:600}
.take{background:var(--bg2);border:1px solid var(--line);border-radius:12px;padding:6px 16px;margin-bottom:26px}
.take li{font-size:calc(var(--fs)*0.7941);color:var(--fg2);line-height:1.85;margin:10px 0}
.take ul{margin:0;padding-left:18px}
.take b{color:var(--fg)}
.gloss{display:flex;flex-wrap:wrap;gap:8px}
.gterm{border:1px solid var(--line)!important;background:var(--bg2)!important;border-radius:8px;
  padding:7px 11px!important;font-size:calc(var(--fs)*0.7353)!important;color:var(--fg2)!important;
  border-bottom:1px solid var(--line)!important}
.gterm em{display:block;font-style:normal;font-size:calc(var(--fs)*0.6176);color:var(--fg3);margin-top:2px}
.src{font-size:calc(var(--fs)*0.6765);color:var(--fg3);line-height:1.85;margin-top:26px;padding-top:16px;
  border-top:1px solid var(--line)}
.mask{position:fixed;inset:0;background:rgba(0,0,0,.55);opacity:0;pointer-events:none;
  transition:opacity .22s;z-index:70}
.mask.on{opacity:1;pointer-events:auto}
.sheet{position:fixed;left:0;right:0;bottom:0;z-index:80;background:var(--card);
  border-radius:18px 18px 0 0;padding:8px 20px calc(22px + env(safe-area-inset-bottom));
  transform:translateY(102%);transition:transform .28s cubic-bezier(.32,.72,0,1);
  max-height:74vh;overflow-y:auto;box-shadow:0 -8px 32px rgba(0,0,0,.45)}
.sheet.on{transform:translateY(0)}
.sh-bar{width:36px;height:4px;border-radius:2px;background:#3b424b;margin:6px auto 16px}
.sh-en{font-size:calc(var(--fs)*0.6765);letter-spacing:.04em;color:var(--ac2);margin-bottom:4px;font-style:italic}
.sh-cn{font-size:calc(var(--fs)*1.1176);font-weight:600;margin-bottom:12px;line-height:1.4}
.sh-d{font-size:calc(var(--fs)*0.8235);line-height:1.85;color:var(--fg2)}
.sh-x{width:100%;margin-top:20px;padding:12px;border-radius:10px;border:1px solid var(--line);
  background:var(--bg2);color:var(--fg2);font-size:calc(var(--fs)*0.8235);font-family:inherit;cursor:pointer}
/* ---- 悬浮目录（FAB + 底部抽屉） ---- */
section.sec{scroll-margin-top:80px}
.tocfab{position:fixed;right:14px;bottom:calc(74px + env(safe-area-inset-bottom));z-index:66;
  display:flex;align-items:center;gap:5px;padding:8px 11px;border-radius:20px;opacity:.9;
  border:1px solid #39414b;background:rgba(32,36,42,.94);color:var(--fg2);
  -webkit-backdrop-filter:blur(12px);backdrop-filter:blur(12px);
  font-family:inherit;font-size:calc(var(--fs)*0.6765);font-weight:600;line-height:1;cursor:pointer;
  box-shadow:0 5px 20px rgba(0,0,0,.45);-webkit-tap-highlight-color:transparent}
.tocfab span{color:var(--ac);font-size:calc(var(--fs)*0.7647);line-height:1}
.tocfab:active{transform:scale(.94);opacity:1}
.tocmask{position:fixed;inset:0;background:rgba(0,0,0,.58);opacity:0;pointer-events:none;
  transition:opacity .22s;z-index:82}
.tocmask.on{opacity:1;pointer-events:auto}
.tocpanel{position:fixed;left:0;right:0;bottom:0;z-index:84;background:var(--card);
  border-radius:18px 18px 0 0;transform:translateY(102%);
  transition:transform .28s cubic-bezier(.32,.72,0,1);
  max-height:78vh;overflow-y:auto;-webkit-overflow-scrolling:touch;
  padding:8px 0 calc(18px + env(safe-area-inset-bottom));
  box-shadow:0 -8px 32px rgba(0,0,0,.5)}
.tocpanel.on{transform:translateY(0)}
.tocp-h{display:flex;justify-content:space-between;align-items:baseline;
  position:sticky;top:0;z-index:2;background:var(--card);
  padding:4px 20px 10px;font-size:calc(var(--fs)*0.8235);font-weight:600;color:var(--fg)}
.tocp-h span{font-size:calc(var(--fs)*0.6471);font-weight:400;color:var(--fg3)}
.tocp-list{list-style:none;margin:0;padding:0 12px}
.tocp-list a{display:flex;align-items:baseline;gap:10px;padding:10px 8px;border-radius:8px;
  text-decoration:none;color:var(--fg2);font-size:calc(var(--fs)*0.7941);line-height:1.45;
  border-bottom:1px solid rgba(44,50,58,.55)}
.tocp-list a b{flex:0 0 auto;min-width:56px;color:var(--ac);font-size:calc(var(--fs)*0.6765);font-weight:600;
  font-variant-numeric:tabular-nums}
.tocp-list a.on{background:rgba(224,164,88,.13);color:var(--fg)}
.tocp-x{display:block;width:calc(100% - 40px);margin:16px auto 0;padding:12px;
  border-radius:10px;border:1px solid var(--line);background:var(--bg2);
  color:var(--fg2);font-family:inherit;font-size:calc(var(--fs)*0.8235);cursor:pointer}
"""

JS = """
(function(){
  var sheet=document.getElementById('sheet'),mask=document.getElementById('mask'),
      e1=document.getElementById('shEn'),e2=document.getElementById('shCn'),e3=document.getElementById('shD');
  document.addEventListener('click',function(e){
    var t=e.target.closest('.term');
    if(t){var d=TERMS[t.getAttribute('data-k')];if(!d)return;
      e1.textContent=d[0];e2.textContent=d[1];e3.textContent=d[2];
      sheet.classList.add('on');mask.classList.add('on');e.preventDefault();return;}
    if(e.target.closest('.sh-x')||e.target===mask){
      sheet.classList.remove('on');mask.classList.remove('on');}
  });
  var fs=17,root=document.documentElement;
  document.getElementById('fs').addEventListener('click',function(){
    fs=fs>=20?16:fs+1;root.style.setProperty('--fs',fs+'px');
    this.textContent=fs>=20?'Aa-':'Aa';});
  var bar=document.getElementById('bar');
  function s(){var h=document.documentElement.scrollHeight-window.innerHeight;
    bar.style.width=(h>0?Math.min(100,window.scrollY/h*100):0)+'%';}
  window.addEventListener('scroll',s,{passive:true});s();

  /* ---------- 悬浮目录 ---------- */
  var fab=document.getElementById('tocFab'),
      panel=document.getElementById('tocPanel'),
      tmask=document.getElementById('tocMask'),
      tclose=document.getElementById('tocClose'),
      links={},cur=null;
  panel.querySelectorAll('a[data-sec]').forEach(function(a){
    links[a.getAttribute('data-sec')]=a;
  });
  var secs=[].slice.call(document.querySelectorAll('section.sec[id]'));
  function tocOpen(){panel.classList.add('on');tmask.classList.add('on');
    fab.setAttribute('aria-expanded','true');mark(true);
    var a=cur&&links[cur];
    if(a)panel.scrollTop=Math.max(0,a.offsetTop-panel.clientHeight/2);}
  function tocClose(){panel.classList.remove('on');tmask.classList.remove('on');
    fab.setAttribute('aria-expanded','false');}
  fab.addEventListener('click',function(e){e.stopPropagation();
    panel.classList.contains('on')?tocClose():tocOpen();});
  tmask.addEventListener('click',tocClose);
  tclose.addEventListener('click',tocClose);
  panel.addEventListener('click',function(e){
    if(e.target.closest('a[data-sec]'))tocClose();});
  function mark(center){
    var y=window.scrollY+140,found=null,i;
    for(i=0;i<secs.length;i++){if(secs[i].offsetTop<=y)found=secs[i];else break;}
    if(!found&&secs.length)found=secs[0];
    if(!found||found.id===cur)return;
    if(cur&&links[cur])links[cur].classList.remove('on');
    cur=found.id;
    var a=links[cur];
    if(a){a.classList.add('on');
      if(center)panel.scrollTop=Math.max(0,a.offsetTop-panel.clientHeight/2);}
  }
  var tick=false;
  window.addEventListener('scroll',function(){
    if(tick)return;tick=true;
    requestAnimationFrame(function(){tick=false;mark(false);});
  },{passive:true});
  mark(false);
  document.addEventListener('keydown',function(e){
    if(e.key==='Escape'){sheet.classList.remove('on');mask.classList.remove('on');tocClose();}});
})();
"""

HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="theme-color" content="#131518">
<title>{{TITLE}}</title>
<style>{{CSS}}</style>
</head>
<body>
<div class="prog"><i id="bar"></i></div>
<header>
  <div class="hd-l"><div class="hd-t">{{HEDT}}</div><div class="hd-s">{{HEDS}}</div></div>
  <button id="fs">Aa</button>
</header>
<main>
  <section class="hero">
    <div class="kicker">{{KICKER}}</div>
    <h1>{{CN}}<span>{{SUB}}</span></h1>
    <p class="lede">{{LEDE}}</p>
    <div class="legend">
      <div class="lg"><span class="sw sw-en">原文 / 译文</span>衬线体是英文原文，下面带竖线的是中文译文，逐段对应。</div>
      <div class="lg"><span class="sw sw-ed">编者说明</span>青色卡片、带“编者”标签的，是编者添加的解读与补充，<b>不是原文</b>。</div>
      <div class="lg"><span class="sw sw-nt">注</span>琥珀色可折叠卡片，讲原文里容易卡住的点。</div>
    </div>
    <div class="guide"><h3>{{GT}}</h3><ul>{{GLIST}}</ul></div>
  </section>
  {{BODY}}
  <section class="end">
    <h2>一页纸回顾（编者）</h2>
    <div class="take"><ul>{{TAKE}}</ul></div>
    <h2>术语速查（点开看英文原文）</h2>
    <div class="gloss">{{GLOSS}}</div>
    <p class="src">{{SRC}}</p>
  </section>
</main>
<button class="tocfab" id="tocFab" aria-label="打开目录" aria-expanded="false">
  <span aria-hidden="true">☰</span>目录
</button>
<div class="tocmask" id="tocMask"></div>
<nav class="tocpanel" id="tocPanel" aria-label="章节目录">
  <div class="sh-bar"></div>
  <div class="tocp-h">本章目录<span>{{TOCN}} 节 · 点按跳转</span></div>
  <ol class="tocp-list">{{TOCP}}</ol>
  <button class="tocp-x" id="tocClose">关闭</button>
</nav>
<div class="mask" id="mask"></div>
<div class="sheet" id="sheet" role="dialog" aria-modal="true" aria-label="术语解释">
  <div class="sh-bar"></div>
  <div class="sh-en" id="shEn"></div>
  <div class="sh-cn" id="shCn"></div>
  <div class="sh-d" id="shD"></div>
  <button class="sh-x">关闭</button>
</div>
<script>
var TERMS = {{TERMS}};
{{JS}}
</script>
</body>
</html>
"""

def build():
    body = "".join(sec_html(s, i) for i, s in enumerate(SECTIONS))
    tocp = "".join(
        '<li class="l1"><a href="#s%s" data-sec="s%s"><b>%s</b>%s</a></li>'
        % (s["num"].replace(".", "-"), s["num"].replace(".", "-"), s["num"], s["cn"])
        for s in SECTIONS if s["num"])
    gloss = "".join('<button class="term gterm" data-k="%s">%s<em>%s</em></button>'
                    % (k, html.escape(v[1]), html.escape(v[0])) for k, v in T.items())
    rep = {
        "{{TITLE}}": META["cn"], "{{HEDT}}": META["cn"], "{{HEDS}}": META["en"],
        "{{KICKER}}": META["kicker"], "{{CN}}": META["cn"],
        "{{SUB}}": META["sub"], "{{LEDE}}": META["lede"], "{{GT}}": META["guide_title"],
        "{{GLIST}}": "".join("<li><b>%s。</b>%s</li>" % (a, b) for a, b in META["guide"]),
        "{{BODY}}": body, "{{TOCP}}": tocp,
        "{{TOCN}}": str(len([s for s in SECTIONS if s["num"]])),
        "{{TAKE}}": "".join("<li>%s</li>" % x for x in META["takeaway"]),
        "{{GLOSS}}": gloss, "{{SRC}}": META["source"],
        "{{TERMS}}": json.dumps({k: list(v) for k, v in T.items()}, ensure_ascii=False),
        "{{CSS}}": CSS, "{{JS}}": JS,
    }
    out = HTML
    for k, v in rep.items():
        out = out.replace(k, v)
    with open(META["out"], "w", encoding="utf-8") as f:
        f.write(out)
    print("written:", META["out"], len(out.encode()), "bytes")

if __name__ == "__main__":
    build()
