"""Render a portable, offline parity dashboard from a specific Git revision."""
import argparse
import csv
from html import escape
import io
import json
from pathlib import Path
import subprocess
from urllib.parse import quote


BASE = "https://github.com/sherkevin/cindy-selfhost/blob/"
UPSTREAM = "https://github.com/makecindy/cindy/"
STATUSES = {"已验":"通过","局部":"部分通过","未验":"待验"}


def render(repository, revision):
    if revision.startswith("-"):
        raise ValueError("Expected a Git commit or tag")
    def git(*args):
        return subprocess.check_output(["git","-C",str(repository),*args]).decode("utf-8").strip()
    commit = git("rev-parse","--verify",revision+"^{commit}")
    def read(name):
        return git("show",commit+":selfhost/"+name)
    upstream = json.loads(read("UPSTREAM.json"))["client"]
    directories = set(git("ls-tree", "-r", "-d", "--name-only", upstream["commit"]).splitlines())
    rows = list(csv.DictReader(io.StringIO(read("parity/features.tsv")),delimiter="\t"))
    data = []
    for row in rows:
        status = row["selfhost_status"]
        source = row["upstream"]
        if not source.startswith("https://"):
            view = "tree" if source in directories else "blob"
            source = f'{UPSTREAM}{view}/{upstream["commit"]}/{quote(source)}'
        links = '<a target="_blank" rel="noopener" href="'+escape(source,quote=True)+'">上游依据 ↗</a>'
        if row["local_evidence"] != "-":
            links += ' · <a target="_blank" rel="noopener" href="'+BASE+commit+'/selfhost/'+quote(row["local_evidence"])+'">实测记录 ↗</a>'
        data.append(f'<details data-status="{escape(status)}" data-area="{escape(row["area"])}">'
                    f'<summary><span class="ref">{escape(row["id"])}</span><strong>{escape(row["feature"])}</strong>'
                    f'<span class="area">{escape(row["area"])}</span><b class="state">{STATUSES[status]}</b></summary>'
                    f'<div class="detail"><p>{escape(row["acceptance"])}</p><p class="muted">验收环境 · {escape(row["requires"])}</p>{links}</div></details>')
    options = ''.join(f'<option>{escape(area)}</option>' for area in dict.fromkeys(r["area"] for r in rows))
    totals = {k:sum(row["selfhost_status"] == k for row in rows) for k in STATUSES}
    cards = ''.join(f'<button data-value="{k}" aria-pressed="false"><span>{label}</span><strong>{totals[k]}</strong></button>'
                    for k,label in STATUSES.items())
    title = escape(revision)
    return f'''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Cindy 自托管验收看板</title><style>
:root {{font-family:Inter,"Microsoft YaHei",sans-serif;color:#19352e;background:#f6f7f3;font-synthesis:none}}
* {{box-sizing:border-box}} body {{margin:0}} main {{max-width:1060px;margin:auto;padding:44px 26px 60px}}
h1 {{font-size:clamp(30px,5vw,52px);letter-spacing:-.04em;line-height:1.18;margin:5px 0 12px}} h2 {{margin:0 0 12px;font-size:21px}}
p {{line-height:1.6;margin:6px 0}} a {{color:#075b49;text-underline-offset:3px}} .muted,.ref,.area {{color:#57685e}} .ref {{font:13px ui-monospace,monospace}}
.score, .flow {{display:flex;gap:10px;align-items:stretch;flex-wrap:wrap}} .score {{margin:26px 0}}
.score button {{font:inherit;display:flex;align-items:center;justify-content:space-between;flex:1;min-width:125px;border:1px solid #cbd5ca;border-radius:8px;background:white;text-align:left;padding:12px 18px;cursor:pointer}}
.score strong {{font-size:30px}} button[aria-pressed="true"] {{outline:2px solid #18664c}} .score button:first-child {{background:#ddf2e6}}
.flow {{align-items:center}} .flow b {{background:#e8eee7;border-radius:4px;padding:7px 11px}} .box {{background:#fff;border:1px solid #d2dbd2;border-radius:10px;padding:18px 20px;margin-bottom:24px}}
.filter {{display:flex;align-items:center;flex-wrap:wrap;gap:12px}} select,input {{font:inherit;font-size:15px;padding:8px;border:1px solid #a0afa2;border-radius:4px;background:#fff}} input {{width:min(100%,230px)}}
.list {{margin-top:12px}} details {{border-bottom:1px solid #d2dbd2;background:white}} summary {{cursor:pointer;display:grid;align-items:center;gap:12px;grid-template-columns:48px 1fr 75px 74px;padding:14px 15px}}
summary:focus-visible,button:focus-visible {{outline:3px solid #348c77}} summary strong {{font-size:15px}} .state {{font-size:13px;text-align:center;padding:3px;border-radius:3px;background:#eef0ed}}
[data-status="已验"] .state {{background:#d7f0de;color:#125538}} [data-status="局部"] .state {{background:#fff0ce;color:#704c0b}} .detail {{padding:0 20px 18px 75px}}
.summary {{margin-bottom:16px}} @media(max-width:620px){{main{{padding:23px 14px}}summary{{grid-template-columns:34px 1fr 62px;padding:13px 8px;gap:5px}}.area{{display:none}}.detail{{padding:0 12px 16px}}.score{{gap:6px}}.score button{{min-width:0;padding:8px;flex-direction:column}}.flow{{gap:5px;font-size:13px}}.box{{padding:14px}} }}
</style><main><p class="muted">Cindy Selfhost · {title}</p><h1>自托管功能验收</h1>
<p>对齐官方 {escape(upstream["tag"])}。共 {len(rows)} 项验收，覆盖 {len(set(r["area"] for r in rows))} 个领域。点开条目可查看验收条件和证据。</p>
<div class="score">{cards}</div>
<section class="box"><h2>群外负责人怎样协作</h2><div class="flow"><b>负责人派单</b> → <b>群内 Leader</b> → <b>工程师 ⇄ 审核员</b> → <b>负责人查结果</b></div>
<p>群外负责人可离线，群内进度由执行队列保存。<a href="{BASE}{commit}/selfhost/tests/harness/TEAM.zh-CN.md" target="_blank" rel="noopener">查看已发布的运行记录 ↗</a></p></section>
<h2>逐项查看</h2><div class="filter"><label>功能域 <select id="areas"><option value="">全部</option>{options}</select></label><label>查找 <input type="search" id="search" placeholder="功能名称或编号"></label><span id="count" aria-live="polite"></span></div>
<div class="list">{''.join(data)}</div><p class="muted">状态以本次提交的验收条件为准。部分通过的条目仍有待验操作。</p></main>
<script>
const buttons=[...document.querySelectorAll('.score button')], items=[...document.querySelectorAll('details')];
let status='';
function sync(){{ const area=document.querySelector('#areas').value, term=document.querySelector('#search').value.trim().toLowerCase();let n=0;
for(const b of buttons)b.setAttribute('aria-pressed',String(b.dataset.value===status));
for(const row of items){{row.hidden=!!((status&&row.dataset.status!==status)||(area&&row.dataset.area!==area)||!row.textContent.toLowerCase().includes(term));if(!row.hidden)n++;}}
document.querySelector('#count').textContent='显示 '+n+' 项'; }}
for(const b of buttons)b.addEventListener('click',()=>{{status=status===b.dataset.value?'':b.dataset.value;sync()}});
document.querySelector('#areas').addEventListener('change',sync);document.querySelector('#search').addEventListener('input',sync);sync();
</script></html>'''


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ref",required=True,help="Published release tag or commit")
    parser.add_argument("--output",required=True,type=Path)
    args = parser.parse_args()
    args.output.write_text(render(Path(__file__).resolve().parents[2],args.ref),encoding="utf-8")
