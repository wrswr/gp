"""Offline Edge page smoke test. Prices and ranks below are synthetic fixtures."""
from pathlib import Path
import html, os, re, subprocess, tempfile

ROOT=Path(__file__).resolve().parents[1]
EDGE=Path(os.environ.get("EDGE_BIN",r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"))

def main():
    if not EDGE.is_file():
        raise SystemExit("Edge executable unavailable")
    template=(ROOT/"webui/templates/stock_analysis_home.html").read_text(encoding="utf-8")
    fn=template[template.index("async function renderThreeDayScenario("):
                template.index("        function clamp(value, min, max)")]
    module=(ROOT/"webui/static/lumo_conditional_scenarios.js").read_text(encoding="utf-8")
    css=template[template.index("<style>")+7:template.index("</style>")]
    fixture=r"""
    const $=()=>({value:'daily'}), quickHistoryDateRange=()=>({start:null,end:null});
    const escapeHtml=String, formatPrice=n=>Number(n).toFixed(2);
    const classifyThreeDayPattern=()=>({label:'',evidence:[]});
    const calls=[];
    const bars=Array.from({length:80},(_,i)=>({date:new Date(Date.UTC(2020,8,i+1)).toISOString().slice(0,10),
      open:20+i*.02,high:20.1+i*.02,low:19.9+i*.02,close:20.02+i*.02,volume:100}));
    const day=bars.at(-1).date, cut=day+'T18:00:00+08:00';
    const ref={code:'600171',source:'fixture',batch_id:'b',payload_sha256:'a'.repeat(64),received_at:day+'T16:00:00+08:00'};
    const meta={data_as_of:day,source:'fixture',price_adjustment:'qfq',
      adjustment_contract:{adjustment_mode:'qfq',basis_reference_status:'known',basis_reference:'front_adjusted_as_of_'+day},
      source_observation_refs:[ref],forecast_target_session:'next',next_session_after_data:'next'};
    const stock={code:'600171',risk:65,market_observation_cutoff_at:cut,
      market_data_provenance:{data_as_of:day,observation_batch_refs:[ref]},
      review_context:{short_heat:{available:true,level:'未触发组合',block_recommendation:false}}};
    let rank={status:'unavailable',signal_date:'2020-01-01',rank_percentile:89.71,pool_count:34,pool_id:'old'};
    async function requestJson(url){calls.push(url);
      const code=new URL(url,'http://local').searchParams.get('code');
      return {...rank,chart_evidence:{code,day,batch_id:'b',payload_sha256:'a'.repeat(64),
        chips:{available:true,latest_close:bars.at(-1).close,profit_ratio_pct:65,loss_ratio_pct:35,
          avg_cost:20.5,peak_price:20.4,distribution_fade_risk:false,profile:[{price:20.4,weight:1}]},
        price_action:{available:true,counts:{gap_up_fade_3d:0},signals:[]}}};}
    window.lumoC6LoadTargetForecasts=async()=>({success:true,forecasts:[]});
    const panel=document.getElementById('panel');
    function check(x,msg){if(!x)throw Error(msg);}
    (async()=>{
      await renderThreeDayScenario(bars,'fixture',panel,null,stock,meta);
      check(panel.textContent.includes('缺同股、同锚、同池'),'stale rank must be missing');
      check(!panel.textContent.includes('89.71%'),'stale rank leaked');
      check(panel.querySelector('svg[role=img]'),'chart missing');
      check(panel.querySelector('table'),'table missing');
      rank={status:'available',signal_date:day,rank_percentile:70,pool_count:10,pool_id:'fixture'};
      const ref2={...ref,code:'002617'};
      await renderThreeDayScenario(bars,'fixture',panel,null,{...stock,code:'002617',
        risk:65,conditional_review_input_refs:[ref2],
        market_data_provenance:{data_as_of:day,observation_batch_refs:[ref2]},
        short_term_data_driven:{code:'002617',input_data:{verified_contract:true,adjustment_mode:'qfq',
          basis_reference:'front_adjusted_as_of_'+day,data_as_of:day,adjustment_anchor_date:day}},
        review_context:{short_heat:{available:true,level:'退潮高风险',block_recommendation:true}}},
        {...meta,source_observation_refs:[ref2]});
      check(panel.textContent.includes('优先防守'),'defense missing');
      check(panel.textContent.includes('70.00%'),'same-day rank missing');
      await renderThreeDayScenario(bars.map(b=>({...b,volume:null})),'fixture',panel,null,stock,meta);
      check(panel.textContent.includes('缺完整 OHLCV') || panel.textContent.includes('缺完整正成交量') || panel.textContent.includes('待核'),'missing volume hidden');
      check(calls.every(u=>u.startsWith('/api/stock/chart-rank-evidence?')),'unexpected request');
      check(panel.scrollWidth<=document.documentElement.clientWidth+2,'horizontal overflow');
      document.getElementById('result').textContent='PASS width='+window.innerWidth;
      document.getElementById('result').dataset.status='pass';
      parent.postMessage({lumoTest:true,status:'pass',width:window.innerWidth},'*');
    })().catch(e=>{document.getElementById('result').textContent=String(e);document.getElementById('result').dataset.status='fail';parent.postMessage({lumoTest:true,status:'fail',error:String(e)},'*');});
    """
    doc='<!doctype html><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><style>'+css+'</style><div id="panel"></div><output id="result"></output><script>'+module+'</script><script>'+fn+'\n'+fixture+'</script>'
    with tempfile.TemporaryDirectory(prefix="lumo-chart-browser-") as tmp:
        page=Path(tmp)/"index.html"
        for width in (1280,390):
            outer='<!doctype html><meta charset="utf-8"><output id="result"></output><script>window.addEventListener("message",e=>{if(e.data&&e.data.lumoTest){const r=document.getElementById("result");r.dataset.status=e.data.status;r.textContent=e.data.error||("PASS viewport="+e.data.width);}})</script>'
            outer+='<iframe style="border:0;width:'+str(width)+'px;height:800px" srcdoc="'+html.escape(doc,quote=True)+'"></iframe>'
            page.write_text(outer,encoding="utf-8")
            args=[str(EDGE),"--headless=new","--disable-gpu","--no-first-run","--disable-extensions",
                  "--disable-background-networking","--disable-component-update","--disable-sync",
                  "--host-resolver-rules=MAP * ~NOTFOUND","--user-data-dir="+str(Path(tmp)/("profile"+str(width))),
                  "--window-size=1500,1000","--virtual-time-budget=3000","--dump-dom",page.as_uri()]
            run=subprocess.run(args,capture_output=True,text=True,encoding="utf-8",errors="replace",timeout=45)
            match=re.search(r'<output id="result"[^>]*>(.*?)</output>',run.stdout,re.S)
            if not match or 'data-status="pass"' not in match.group(0):
                raise AssertionError("Edge page failed: "+(html.unescape(match.group(1)) if match else run.stderr[-600:]))
            print(html.unescape(match.group(1)))
if __name__=="__main__": main()
