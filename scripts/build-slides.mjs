// Build in a private directory with a local copy of the presentation authoring tools.
import fs from "node:fs/promises";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { Presentation, PresentationFile } from "@oai/artifact-tool";
import { execFileSync } from "node:child_process";
import assert from "node:assert/strict";

const { TOOLS_DIR, RUNTIME_PYTHON }=process.env;
if(!TOOLS_DIR||!RUNTIME_PYTHON) throw new Error("Supply TOOLS_DIR and RUNTIME_PYTHON");
const helper=(name)=>import(pathToFileURL(path.join(TOOLS_DIR,name)).href);
const {defineLayoutSlot, fillLayoutSlot,addSlideNumber}=await helper("native_layout_slots.mjs");
const {makeSpeakerNotesParagraphs,resolvePresentationFont,applyPresentationChartFont,finalizePresentation}=await helper("artifact_tool_utils.mjs");
const src=path.resolve(process.argv[2]??"metrics.json");
const preview=process.argv.includes("--preview");
const d=JSON.parse(await fs.readFile(src,"utf8"));
if(!!d.preview!==preview)throw new Error("Use --preview for layout previews only");
const workspaceDir=path.resolve(process.argv[3]??"deck-work");
const stage=path.join(workspaceDir,"draft");
const out=path.join(workspaceDir,"deliverable");
for(const f of [stage,out])await fs.mkdir(f,{recursive:true});
const font=resolvePresentationFont({fontFamily:"Arial"});
const fontPolicy={basis:"design",families:[font]};
const W=1280,H=720, X=68,R=1212,BW=R-X;
const t={ink:"#102F39",slate:"#415B65",muted:"#526C73",bg:"#FBFCF9",teal:"#036C5C",sea:"#9EEBC9",pale:"#DDF1E9",white:"#FFFFFF",warm:"#AD482A",dark:"#0C3039",clear:"#B8D2D4",soft:"#EDF2F1",line:"#CCDAD8",grey:"#7794A1"};
const pres=Presentation.create({slideSize:{width:W,height:H}});
const pos=(left,top,width,height)=>({left,top,width,height});
const noLine={style:"solid",fill:"none",width:0};
const sty=(pt,c,bold=false,more={})=>({typeface:font,fontSize:pt+"pt",color:c,bold,alignment:"left",verticalAlignment:"top",autoFit:"none",wrap:"square",insets:0,...more});
const fmt=(n,k=2)=>Number(n).toFixed(k);
const signed=(n,k=2)=>(n<0?"−":n>0?"+":"")+fmt(Math.abs(n),k);
const percent=(n,k=1)=>fmt(n*100,k)+"%";
const dollars=(n,k=4)=>"$"+fmt(n,k);
const integer=n=>Math.round(n).toLocaleString("en-US");
const sum=a=>a.reduce((x,y)=>x+y,0);
const sql=d.bird.splits, perf=d.perf.splits.test;
const version=d.perf.snapshot.source;
const ledger=d.accounting.ledger;
const notesLog=[],tableOwners=[],chartOwners=[],sources=[];
const control=d.bird.snapshot.source;
const heading=(s)=>{if(!s||s.trim().endsWith("."))throw Error("Check heading "+s);return s;};
function master(name,bg,pageNo){
  const m=pres.masters.add(name);
  m.background.fill=bg;
  if(pageNo)addSlideNumber(m,{position:pos(1150,660,62,24),style:sty(11,bg===t.dark?t.clear:t.muted,false,{alignment:"right"})});
  return m;
}
const lightMaster=master("Findings",t.bg,true);
const darkMaster=master("Case studies",t.dark,true);
const coverMaster=master("Front page",t.dark,false);
function layout(name,master,definitions){
  const l=pres.layouts.add(name);l.setParentLayoutId(master.id);
  const slots=definitions.map(([nm,type,position,style],index)=>defineLayoutSlot(l,{name:nm,type,index,position,style,bodySubtitle:false}));
  return {l,slots};
}
function put(layout,values,bg){
  const slide=pres.slides.add({layoutId:layout.l.id});
  slide.background.fill=bg;
  assert.equal(layout.slots.length,values.length);
  layout.slots.forEach((slot,i)=>fillLayoutSlot(slide,slot,values[i]));
  if(preview)text(slide,"Private preview label","LAYOUT ONLY    /    DEVELOPMENT DATA",X,690,930,26,11,t.warm,true);
  return slide;
}
const coverLayout=layout("Title and research question",coverMaster,[
 ["Title","title",pos(X,134,BW,235),sty(65,t.white,true)],
 ["Subtitle","subtitle",pos(X+3,397,1070,116),sty(26,t.sea)],
 ["Date","body",pos(X+3,613,600,42),sty(16,t.clear,false,{italic:true})]
]);
function headline(name,base,dark){
  return layout(name,base,[
   ["Title","title",pos(X,48,BW,65),sty(32,dark?t.white:t.ink,true)],
   ["Subtitle","subtitle",pos(X,119,BW,69),sty(18,dark?t.clear:t.slate)],
   ["Footnote","body",pos(X,644,1058,38),sty(11,dark?t.clear:t.muted,false,{italic:true,verticalAlignment:"bottom"})]
  ]);
}
const light=headline("Research evidence",lightMaster,false);
const dark=headline("Worked example",darkMaster,true);
function page(title,sub,foot="",isDark=false){
  return put(isDark?dark:light,[heading(title),heading(sub),foot],isDark?t.dark:t.bg);
}
function text(s,name,copy,x,y,w,h,pt,c=t.ink,bold=false,options={}){
  if(name.toLowerCase().includes("heading"))heading(copy);
  const shape=s.shapes.add({name,geometry:"textbox",position:pos(x,y,w,h),fill:"none",line:noLine});
  shape.text=copy;shape.text.style=sty(pt,c,bold,options);
  return shape;
}
function label(s,title,x,y,w,dark=false){
  return text(s,"Panel heading",title.toUpperCase(),x,y,w,35,15,dark?t.sea:t.ink,true);
}
function notes(s,cues,sources){
  const content=makeSpeakerNotesParagraphs({cues,sources});
  s.speakerNotes.text=content;
  notesLog.push({cues,sources});
}
function table(s,values,widths,y,heights,config={}){
  const {left=X,size=17,headerSize=14,focus=-1,accent=[],labels=[0],fontStyles={},white=false}=config;
  const rows=values.length,cols=widths.length;
  assert(rows===heights.length&&values.every(a=>a.length===cols));
  const a=s.tables.add({rows,columns:cols,...pos(left,y,sum(widths),sum(heights)),columnWidths:widths,values});
  tableOwners.push(pres.slides.items.length);
  a.styleOptions={headerRow:false,bandedRows:false,bandedColumns:false,firstColumn:false};
  a.borders.assign({style:"solid",fill:t.bg,width:2});
  for(let r=0;r<rows;r++){
    a.rows[r].height=heights[r];
    for(let c=0;c<cols;c++){
      const el=a.getCell(r,c),key=r+"/"+c;
      const col=accent.includes(c);
      const neg=String(values[r][c]).startsWith("−");
      const bg=r===0?t.ink:r===focus?t.pale:(!white&&r%2===0)?t.soft:t.bg;
      const fg=r===0?t.white:col?(neg?t.warm:t.teal):t.ink;
      el.fill=bg;
      const b= r===0||r===focus||col||c===0;
      el.text.style={typeface:font,fontSize:(r?size:headerSize)+"pt",alignment:labels.includes(c)?"left":"right",color:fg,bold:b,...(fontStyles[key]||{})};
      el.margins={top:5,bottom:5,left:14,right:14};el.anchor="center";
      el.borders={top:{style:"solid",fill:t.bg,width:1},bottom:{style:"solid",fill:t.line,width:1},left:{style:"solid",fill:bg,width:0},right:{style:"solid",fill:bg,width:0}};
    }
  }
  return a;
}
function chart(s,frame,cats,series,format,max,step,source){
  const axis={typeface:font,fontSize:18.666666666666668,fill:t.slate};
  const chart=s.charts.add("bar",{
    position:frame,hasLegend:true,legend:{position:"top",textStyle:{...axis,bold:true}},
    categories:cats,series:series.map(([name,values,fill])=>({name,values:values.map(x=>Number(x.toFixed(8))),valuesFormatCode:format,fill,line:noLine})),
    barOptions:{direction:"column",grouping:"clustered",gapWidth:103,overlap:0},
    chartFill:t.bg,chartLine:noLine,plotAreaFill:t.bg,plotAreaLine:noLine,
    xAxis:{textStyle:{...axis,bold:true},line:{style:"solid",fill:t.grey,width:1},majorTickMark:"none",minorTickMark:"none"},
    yAxis:{textStyle:axis,numberFormatCode:format,min:0,max,majorUnit:step,line:noLine,majorGridlines:{style:"solid",width:1,fill:t.line}},
    dataLabels:{showValue:true,showSeriesName:false,showLegendKey:false,showCategoryName:false,numberFormatCode:format,numberFormatSourceLinked:false,position:"outEnd",textStyle:{typeface:font,fontSize:20,bold:true,fill:t.ink}}
  });
  applyPresentationChartFont(chart,{fontFamily:font});
  chartOwners.push(pres.slides.items.length);
  sources.push(source);
}
function stack(s,x,w,items,top=213,gap=203,dark=false){
  for(let j=0;j<items.length;j++){
    const y=top+j*gap, [title,para]=items[j];
    label(s,title,x,y,w,dark);
    text(s,"Explanation "+(j+1),para,x,y+42,w,gap-51,18,dark?t.white:t.slate);
  }
}
function processRows(s,items,dark=false){
  const y0=210,step=142;
  for(let j=0;j<items.length;j++){
    const [topic,copy]=items[j],top=y0+j*step;
    text(s,"Step "+(j+1),"0"+(j+1),X,top,85,83,33,dark?t.sea:t.teal,true);
    text(s,"Panel heading",topic.toUpperCase(),X+104,top+11,258,75,16,dark?t.white:t.ink,true);
    text(s,"Explanation "+(j+1),copy,X+385,top+5,BW-385,126,19,dark?t.white:t.slate);
  }
}

{
 const s=put(coverLayout,["A self-improving\nharness for Qwen","How Qwen checks SQL answers\nand speeds up Python code","December 2026"],t.dark);
 notes(s,["What changes if the model weights stay fixed and the software around the model can learn from failures?",
          "GLM proposes changes during development. The final agent works with Qwen and local tools alone."],
         ["Project brief, Enabling Self-Evolving Harness for LLM Agents. The model route is recorded in config.json."]);
}
{
 const groups=[["Familiar databases", "test_seen"],["New databases","test_unseen"],["All SQL questions","pooled"]];
 const f=d.transfer;
 const p=f.splits.pooled.paired;
 const s=page("SQL accuracy rose from "+percent(p.control,2)+" to "+percent(p.candidate,2),
    "Qwen attempted 250 public questions three times each, then reviewed those answers",
    "Changes and paired 95% intervals are in percentage points vs. baseline. The first public results were known before the review study.");
 const v=[["SQL questions","Tasks","Baseline","Original","Reviewed","Gain","95% interval"]];
 for(const [label,k] of groups){
   const q=f.splits[k].paired;
   v.push([label,String(q.n),percent(q.control,2),percent(sql[k].frozen.mean,2),percent(q.candidate,2),
      signed(100*q.delta,2),q.ci95.map(x=>signed(100*x,2)).join(" to ")]);
 }
 table(s,v,[239,90,140,127,147,125,276],193,[53,65,65,65],{focus:3,accent:[5],size:16.5});
 label(s,"Where review helped most",X,475,537);
 text(s,"SQL finding","On new databases, review fixed 23 answers and introduced two errors, a net gain of 7.00 points.",X,516,532,116,17.5,t.slate);
 label(s,"Python performance",652,475,535);
 const adjusted=d.audits.symbolic_checks.sensitivity;
 text(s,"Code finding","On seven SymPy tasks, the score rose from 0 to "+fmt(perf.frozen.mean,4)+". Giving zero credit to three faulty edits lowers it to "+fmt(adjusted.frozen.mean,4)+".",652,516,546,116,17.5,t.slate);
 notes(s,["The baseline is a human-designed harness around the same Qwen model. The original SQL version checks submissions. A later review step challenges submitted answers using values measured in SQLite.",
          "The first version gained 10.80 points overall. Reviewing those answers added another 4.80 points. The public tasks were reserved from development, but the earlier summary was already known. The private evaluation was unavailable.",
          "Code performance uses a local continuous score. The extra checks that uncovered three defective edits were outside the original scoring procedure."],
          ["RESULTS.md, Holdout results, Frozen follow-up on the same public SQL questions and Resolving the matrix comparisons.",
           "core/evidence.py, paired. We resample whole tasks 10,000 times with seed 2026."]);
}

{
 const s=page("How a better harness earns its place","Each round changes the tools, instructions or control flow while keeping the model weights fixed",
 "The execution gateway selects Qwen3.6-35B-A3B. GLM-5.3 is available only during development.");
 processRows(s,[["Qwen solves","Qwen queries a database or edits a clean copy of a library. The runner saves the tool calls, answer, grade, time and cost."],
                ["GLM revises","GLM reviews training failures and prior decisions. It edits a copy of the harness or writes a structured policy for the next trial."],
                ["Engineers set the rules","Engineers design the tools and promotion criteria. The runner checks each proposal on development tasks and keeps the previous version if the evidence falls short."]]);
 notes(s,["The engineering work defines what the improvement model can inspect, edit and measure. Changing that interface is the third loop.",
          "The open editor can inspect training tasks and call tools. The smaller policy interface makes generated changes easier to validate.",
          "The earliest work used a more permissive rule. Later experiments used a fixed decision rule and a first-screen checkpoint."],
         ["core/agent.py, ImproverAgent. core/search.py, run and screen. core/improve.py, Loop.decide.",
          "core/gateway.py, Gateway.handle. core/final.py, freeze and verify_frozen."]);
}
{
 const s=page("A valid SQL query can answer the wrong question","Training question 79 asks for a card total across 2017 sets with a non-English translation",
  "Both queries ran successfully. The grader compared their result sets with the reference query on the same database.",true);
 label(s,"Baseline after 10 calls",X,211,450,true);
 text(s,"Baseline query","SELECT DISTINCT language\nFROM set_translations",X,268,486,110,21,t.white,true);
 text(s,"Explanation","The baseline ran out of turns. It returned the last query it used to explore the data, a list of languages.",X,408,463,170,18,t.clear);
 label(s,"Frozen harness after 12 calls",600,211,612,true);
 text(s,"Final query","SELECT SUM(totalSetSize)\nFROM sets\nWHERE releaseDate LIKE '2017-%'\n    AND EXISTS (\n        SELECT 1 FROM set_translations\n        WHERE setCode = sets.code\n            AND language != 'English'\n    )",600,266,612,267,18,t.white);
 text(s,"Explanation","EXISTS counts each set once, even if it has several translations.",600,542,605,89,18,t.sea);
 notes(s,["The final turn offers only the submission tool. Before that, a failed query returns an actionable SQLite error and an empty result triggers one check.",
           "Question 79 is a training example. Its role is to demonstrate the failure mechanism. It cannot tell us how much each change helped on the holdout."],
          ["runs/bird-h1_baseline-train-r1/results.jsonl and runs/bird-g02-train-r1/results.jsonl, question 79.",
           "harnesses/bird/final/harness.py, solve. The displayed SQL preserves the submitted query with whitespace changes."]);
}
{
 const study=d.last_turn;
 if(!study&&!preview)throw Error("Missing last-turn study");
 const s=page("What happens when Qwen must submit an answer?",
    "Both versions saw the same first 11 tool exchanges on 28 training questions that reached the turn limit",
    "Training diagnostic only. The final instruction and tool restriction changed together. The experiment does not isolate column descriptions.");
 const metrics=[["Final-turn choice","Requests","Submissions","Accuracy","Change"]];
 for(const [arm,title] of [["free","Inspect or submit"],["submit","Prompt and submit only"]]){
    const a=study?.arms[arm],p=study?.paired;
    metrics.push([title,a?String(a.tasks*a.repeats):"–",a?String(study.paths[arm].last_submit??0):"–",a?percent(a.mean,2):"–",
                  arm==="free"||!p?"–":signed(p.delta*100,2)+" pts"]);
 }
 table(s,metrics,[353,166,204,197,224],196,[56,70,70],{focus:2,accent:[4],size:17});
 const pathTotal=k=>sum(Object.values(d.bird.actions).map(a=>a[k].paths.probe_only?.attempts??0));
 label(s,"Training comparison",X,441,515);
 text(s,"Study uncertainty",study?"The paired 95% interval runs from "+study.paired.ci95.map(v=>signed(100*v,2)).join(" to ")+" points. "+(study.paired.ci95[0]>0?"The estimate covers only these long sessions.":"The result leaves uncertainty about the effect."):"Study running.",X,491,508,142,18,t.slate);
 label(s,"Independent holdout observation",650,441,555);
 text(s,"Probe frequency","Answers that appeared only in an exploratory query fell from "+pathTotal("baseline")+" to "+pathTotal("frozen")+" across 750 attempts per version.",650,491,550,142,18,t.slate);
 notes(s,["We selected every second-phase g02 training trajectory that reached its final turn. We replayed the earlier calls in SQLite with assistant prose removed and verified the prefix hashes.",
          "Each arm made a single new request on each prefix in each of three runs. Submissions count new submit actions matching the answer that was scored. A previous valid query could also be returned.",
          "The holdout comparison includes several changes. The training result cannot explain all of the 10.8-point gain."],
         ["history/sql-last-turn.json contains the pre-run plan. diagnostics/last_turn.py replays the recorded study.",
          "core/trace_audit.py checks the SQL and the usage recorded on every retained attempt."]);
}
{
 const s=page("The first SQL gains came mostly on familiar databases","The original solver adds column descriptions, checks submissions and reserves a turn to answer",
   "Each pair compares the same held-out questions. The chart shows mean execution accuracy over three runs.");
 chart(s,pos(X,201,695,401),["Familiar (150)","New (100)"],[
  ["Baseline",[sql.test_seen.baseline.mean,sql.test_unseen.baseline.mean],t.grey],
  ["Original",[sql.test_seen.frozen.mean,sql.test_unseen.frozen.mean],t.teal]],"0.0%",.8,.2,
  "BIRD mini-dev. The test_seen and test_unseen records in metrics.json give mean execution accuracy for three runs per arm.");
 stack(s,806,406,[["Familiar databases","Across 450 attempts, the frozen solver returned the wrong number of columns 54 fewer times."],
                   ["New databases","Column-count errors fell by 16, while wrong values rose by 14 and wrong row counts rose by seven."]]);
 notes(s,["The model receives the schema, hints and optional column descriptions. It can inspect actual values before submitting SQL.",
           "The first detected discrepancy defines the failure category. The counts describe which errors moved. They cannot isolate the effect of a particular change."],
          ["RESULTS.md, SQL transfer by database. core/bench_bird.py, grade and diff_kind.",
           "provenance/bird_regrade.json contains 1,500 independent SQLite re-executions."]);
}


{
 const groups=d.bird.groups.filter(r=>r.split==="test_unseen");
 const names={european_football_2:"European football",student_club:"Student club",toxicology:"Toxicology"};
 const s=page("The first solver lost ground on student club",
   "Across the three new databases, the overall gain of 0.67 points concealed one decline",
   "The final column recomputes the difference using just the other two databases. Each question has equal weight.");
 const v=[["New database","Tasks","Baseline","Original","Change","Without this DB"]];
 for(const r of groups){
  const p=r.paired;
  v.push([names[r.group],String(p.n),percent(p.control),percent(p.candidate),signed(p.delta*100,1)+" pts",
         signed(d.bird.omit_database.test_unseen[r.group].delta*100,2)+" pts"]);
 }
 table(s,v,[265,105,167,150,191,266],197,[60,67,67,67],{accent:[4],size:17});
 text(s,"Panel heading","ONE COUNTING ERROR IN STUDENT CLUB",X,495,BW,42,15,t.warm,true);
 text(s,"Error breakdown","The solver made nine more value errors. In one question it summed distinct balances, so two budget lines worth the same amount counted only once.",X,546,1090,88,19,t.slate);
 notes(s,["The baseline was already relatively strong on the student club and toxicology databases. Accuracy went down on one and up slightly on the other.",
          "All 48 student club column entries contained more than just a data type. Available descriptions did not guarantee correct grouping.",
          "Question 306 needs unique member and budget pairs before summing. Two frozen runs used SUM(DISTINCT balance). One summed after a join that could repeat a budget line. The baseline answered twice correctly.",
          "This is a diagnosis after freezing. The example did not guide another solver."],
         ["metrics.json, bird.groups and bird.omit_database. provenance/column_docs.json.",
          "runs/bird-final-test_unseen-r1 through r3, question 306. The 95% question-level interval for each of the three databases includes zero."]);
}
{
 const s=page("What can overturn a submitted query?",
   "The reviewer has two chances to call Qwen and must keep the first answer if review fails",
   "GLM wrote the policy from training evidence. The deployed reviewer uses Qwen and read-only SQLite queries.",true);
 processRows(s,[["Profile the data","The harness samples up to 2,048 rows per referenced table. It reports missing values, repeated keys, common values and storage types."],
                ["Challenge the answer","Qwen checks the requested columns and what each row represents. It can keep the query or propose a replacement and a diagnostic query."],
                ["Test the change","SQLite runs the proposed queries. Qwen sees the results and can keep, replace or repair the answer. The grader stays outside this loop."]],true);
 const info=d.transfer.splits.pooled.frozen.shared;
 notes(s,["The first stage is unchanged. The host preserves its answer and observations. Keeping this stage fixed makes review effects easier to measure.",
          "The reviewer can stop early. For example, matching small result sets keep the original. An invalid repair also cannot replace the first answer.",
          "Across 750 reviewed attempts, "+info.added_calls+" new calls produced "+info.decisions.alternate+" replacements and "+info.decisions.repaired+" repairs. Another "+info.decisions.fallback+" attempts retained the initial answer after a fallback.",
          "This mechanism grew out of earlier development failures. The operator supplied the profiling tools and safety checks. GLM wrote the strategy for when to challenge an answer."],
         ["harnesses/bird/final2/harness.py, profiles, review and solve. The deployed policy is in harnesses/bird/final2/policy.json.",
          "history/bird/policies/g17.json records the training context and GLM proposal. metrics.json, transfer.splits.pooled.frozen.shared."]);
}
{
 const trials=d.bird.history.filter(x=>x.shared_comparison);
 const labels={g14:"Targeted probes",g15:"Independent SQL",g16:"Plan before review",g17:"Column profiles"};
 const s=page("One review strategy passed both development runs",
   "The same model checked its initial answers on 125 development questions from four other databases",
   "First passes only. The screen used the mean of two original runs. From g17, a fixed hash selected the first answer for each question.");
 const rows=[["Review method","Initial hits","Fixed","Lost","Final hits","Decision"]];
 for(const x of trials){
   const p=x.shared_comparison.first;
   const hits=x.result.frozen.positive[0];
   const outcome=x.decision==="accepted"?"Accepted":x.result.frozen.repeats>1?"Unconfirmed":"Rejected";
   rows.push([(labels[x.candidate]??"Review")+" ("+x.candidate+")",String(p.parent_correct),String(p.fixed),String(p.lost),String(hits),outcome]);
 }
 const size=trials.length>5?14.5:16;
 const step=Math.min(61,Math.floor(272/trials.length));
 table(s,rows,[352,151,121,112,151,257],191,[50,...trials.map(()=>step)],{accent:[4],size,labels:[0,5]});
 const y= Math.max(455,257+step*trials.length);
 label(s,"How g17 passed confirmation",X,y,BW);
 text(s,"Review threshold","On the second pass, column profiles helped turn 71 correct answers into 80. Over both runs, accuracy rose from 58.0% to 64.4%, with one stable fix and no stable losses.",X,y+41,1112,95,17.5,t.slate);
 notes(s,["The original public SQL comparison was already known when this follow-up began. These are development figures. The databases differ from those used to train this review stage, but the development pool had been used before.",
          "Each reviewer starts from g02 actions re-executed in SQLite and makes new Qwen calls. The logged source and answer hash must match. Full costs include both stages. No scores are shown to the executor.",
          "Starting with g17, a fixed hash of question IDs assigns the source draw. Confirmation swaps the source on every question. The protocol keeps the two-run average and all previous decisions.",
          "Clearing the first screen is necessary for score-based selection. The confirmation also requires a sustained gain, the bootstrap check and the stable regression guard."],
         ["history/transfer-plan.json, history/transfer-pairing.json and history/design-v3.json. metrics.json, bird.history and shared_comparison.",
          "Run ./rsi inspect --bench bird --candidate g14 to reproduce the first example."]);
}

{
 const transfer=d.transfer;
 if(!transfer && !preview)throw Error("The frozen SQL follow-up is missing");
 if(transfer){
   const groups=transfer.groups.filter(x=>x.split==="test_unseen");
   const p=transfer.reviews.test_unseen;
   const rate=transfer.splits.test_unseen.paired;
   const s=page("Review added "+fmt(100*p.paired.delta,1)+" points on new databases",
     "Correct answers rose from 187 to 208 across three runs of the same 100 questions",
     "Follow-up on the same public questions. Original tool actions were replayed in SQLite. Qwen made fresh review calls.");
   const names={european_football_2:"Football",student_club:"Student club",toxicology:"Toxicology"};
   chart(s,pos(X,202,718,413),groups.map(g=>names[g.group]),[
      ["Original",groups.map(g=>g.review.paired.control),t.grey],
      ["Reviewed",groups.map(g=>g.review.paired.candidate),t.teal]],"0.0%",.9,.15,
      "BIRD mini-dev. The transfer.groups table in metrics.json reports execution accuracy on 31 football, 37 club and 32 toxicology questions, each run three times.");
   stack(s,819,393,[["What changed","Of "+p.changed+" changed queries, "+p.corrected+" became correct and "+p.lost+" became incorrect. The other ten stayed wrong."],
          ["Across runs","Accuracy rose from "+percent(p.paired.control,2)+" to "+percent(rate.candidate,2)+". The paired 95% interval for the gain was "+p.paired.ci95.map(v=>signed(100*v,2)).join(" to ")+" points."]],207,208);
   notes(s,["The review used only Qwen and SQLite at evaluation time. The stronger model designed the policy using training failures. Development confirmed the reviewer before we scored it on the public holdout.",
            "The original public aggregate was already known, so the follow-up is a paired comparison. The three new-database runs went from 63, 63 and 61 correct to 69, 71 and 68. The 100 questions are the resampling units.",
            "Against the original human baseline the change was "+signed(rate.delta*100,2)+" points. Leaving out one database at a time leaves a positive change of 2.90 to 11.11 points. Three databases give limited evidence about a wider population.",
            "Seventeen questions improved in total and two declined. One was fixed on every pass. The other gains varied across runs."],
           ["metrics.json, transfer.groups, transfer.reviews.test_unseen and transfer.omissions. history/transfer-frozen.json and provenance/transfer_regrade.json."]);
 }
}
{
 const s=page("A player should count once in the average",
    "The question asks for the height of players above 180 cm who ever appeared in a particular lineup slot",
    "Public football question 172, inspected after freezing. The queries below show the relevant operations in abbreviated form.",true);
 label(s,"Original query",X,208,518,true);
 label(s,"Reviewed query",626,208,565,true);
 text(s,"Original body","SELECT AVG(p.height)\nFROM Match AS m\nJOIN Player AS p\n    ON m.home_player_3 = p.player_api_id\nWHERE p.height > 180",X,265,526,200,17.5,t.white);
 text(s,"Reviewed body","SELECT AVG(height)\nFROM Player\nWHERE height > 180\n    AND player_api_id IN (\n        SELECT DISTINCT home_player_3\n        FROM Match\n    )",626,265,576,225,17.5,t.white);
 text(s,"Original mean","187.05 cm",X,502,502,61,28,t.sea,true);
 text(s,"Reviewed mean","186.43 cm",626,502,542,61,28,t.sea,true);
 text(s,"Original explanation","Frequent appearances carry more weight.",X,572,509,64,17,t.white);
 text(s,"Revised explanation","All three runs matched the reference.",626,572,556,64,17,t.white);
 notes(s,["The original answer took a mean over appearances. The final result was only 0.62 centimetres off, but the unit of analysis was wrong. Qwen selected distinct player identifiers before averaging.",
          "The slide abbreviates the SQL. The recorded revision joined a subquery of distinct identifiers and rounded to two decimal places. An IN predicate shows the same membership test here.",
          "Two corrections elsewhere introduced errors. Question 167 added an unrequested average to the player name. Question 493 counted the same connection twice. A valid SQL query can still have the wrong output."],
         ["runs/bird-final-test_unseen-r1 through r3 and runs/bird-final2-test_unseen-r1 through r3, question 172. RESULTS.md, Where the new-database gains came from."]);
}
{
 const live=d.live_check, n=live.reviewed.tasks*live.reviewed.repeats;
 const f=d.audits.fidelity.test_unseen;
 const s=page("How well does the gain hold up?",
   "A stricter scoring rule and a small live run test two different assumptions about the SQL result",
   "The live check uses nine of the same public questions. These 27 fresh attempts stay separate from the main comparison.");
 const v=[["New databases","Attempts","Original","Reviewed","Change"]];
 function row(label,n,x,y){
    v.push([label,String(n),x+"  ("+percent(x/n,1)+")",y+"  ("+percent(y/n,1)+")",signed(100*(y-x)/n,2)+" pts"]);
 }
 row("Original scoring",f.final.total,f.final.correct,f.final2.correct);
 row("Stricter scoring",f.final.total,f.final.both,f.final2.both);
 row("Same nine in the main study",n,sum(live.previous_on_same_ids.final),sum(live.previous_on_same_ids.final2));
 row("Nine with both stages live",n,sum(live.initial),sum(live.reviewed.positive));
 table(s,v,[348,126,226,235,209],188,[50,53,53,53,53],{accent:[4],size:16.5});
 label(s,"Stricter scoring",X,480,524);
 text(s,"Scoring rule","Require a table read in the final query and the same number of copies of each row as in the reference result.",X,522,524,110,17,t.slate);
 label(s,"Live requests",646,480,564);
 text(s,"Live cost","Both stages ran from scratch for "+dollars(live.provider_usd,4)+" in total. Two answers improved, but nine questions leave the effect uncertain.",646,522,552,110,17,t.slate);
 notes(s,["The main comparison uses the same three first answers, regenerated SQLite observations and fresh review calls. It measures the effect of review under a controlled starting point.",
          "The stricter rule excludes five reviewed answers that did not read a table and three whose duplicate counts differed. Reading a table cannot prove semantic correctness.",
          "The live sample was fixed by hashing question IDs while the main follow-up was in progress. Its initial scores were 4, 3 and 5 of 9. Review yielded 4, 5 and 5. The paired interval spans zero to 18.52 percentage points.",
          "The historical baseline on these same questions was 16 of 27. It was not rerun in the live check. The full set contains far more distinct questions."],
         ["history/transfer-live-check.json, diagnostics/live_check.py and provenance/live_check.json.",
          "metrics.json, audits.fidelity.test_unseen. RESULTS.md, Fresh end-to-end spot check and SQL score sensitivity."]);
}
{
 const a=d.audits.agreement, q=a.questions, trial=a.splits.test_unseen.final2, c=trial.correct_repeats;
 const s=page("Qwen missed "+trial.never_correct+" questions in all three runs",
    "On "+trial.same_wrong+" of them, Qwen returned the same incorrect result every time, even after review",
    "Voting is a retrospective estimate using all six orders of the same three draws. It does not affect the frozen score.");
 const v=[["Database","All three right","Two right","One right","All three wrong"]];
 for(const [db,label] of [["european_football_2","Football"],["student_club","Student club"],["toxicology","Toxicology"]]){
    const scores=q.filter(x=>x.database===db).map(x=>sum(x.scores));
    v.push([label,...[3,2,1,0].map(k=>String(scores.filter(x=>x===k).length))]);
 }
 v.push(["All new databases",...c.slice().reverse().map(String)]);
 table(s,v,[285,227,177,177,278],186,[49,55,55,55,55],{focus:4,size:17});
 label(s,"What voting could add",X,485,541);
 text(s,"Vote estimate","Stop at two matching results or try a third. Estimated accuracy rises from "+percent(trial.paired.control,2)+" to "+percent(trial.paired.candidate,2)+".",X,525,534,108,17.5,t.slate);
 label(s,"Cost and uncertainty",651,485,536);
 text(s,"Caution","Voting costs "+fmt(trial.vote_usd/trial.single_usd,2)+"× as much per question. The 95% interval for the gain spans "+trial.paired.ci95.map(x=>signed(100*x,1)).join(" to ")+" points.",651,525,552,108,17.5,t.slate);
 notes(s,["Among the 92 failed attempts, the first discrepancy was a wrong value in 47 and a wrong row count in 31. Nine results were numerically close and five had the wrong number of columns.",
          "The retrospective selector uses agreement on executed row sets, with the first executable query as the fallback. It never receives the reference answer or a grade.",
          "Averaging all six orders avoids picking a favorable tie breaker. Each order reuses the very same three runs. More sampling can resolve some fluctuations, but it cannot repair three identical mistakes.",
          "The cost counts both Qwen stages for each consumed attempt. A future test would need a fresh set of databases and a separate, fixed inference budget."],
         ["diagnostics/agreement.py, choose and aggregate. provenance/sql_agreement.json preserves the execution groupings.",
          "RESULTS.md, What still fails on new databases and Would voting over multiple attempts help?"]);
}

{
 const hasGuard=!!d.capabilities?.examples;
 const s=page("How Qwen moved from reading code to editing it",
    "The shell baseline produced no source change in 18 of 21 attempts on seven reserved SymPy workloads",
    "The grader copies library edits into a fresh checkout. It runs the original workload and the supplied covering tests independently.");
 processRows(s,[["Locate the cost","The harness profiles the timed call. Qwen sees the workload, its most expensive functions and numbered source lines."],
                ["Try an edit","Qwen replaces a small block. The harness compiles and times it, runs tests on promising edits and restores the original files after each attempt."],
                ["Keep or undo",hasGuard?"The harness also compares generated examples with the original implementation. It keeps the fastest edit that survives the checks.":"Qwen sees the timing and failure feedback. The harness keeps the fastest edit that passes its checks and discards the others."]]);
 notes(s,["The public SWE-efficiency dataset yielded 39 SymPy candidates. Local compatibility and a measured reference improvement of at least 1.30× left 23. The split contains eight training, eight development and seven holdout workloads.",
          "A speedup under 1.10× or a failed covering test earns zero. Otherwise the score is the logarithm of the observed speedup divided by the logarithm of the reference speedup, capped at one.",
          "Each timed pair runs under a local lock. Provider latency, concurrent workers and unrelated local activity can still affect the measurements."],
         ["splits/perf_instances.json and splits/perf_reference.json document the measured subset.",
          "core/bench_perf.py, grade. harnesses/perf/"+d.perf.name+"/harness.py, solve."]);
}
{
 const guard=d.audits.guard_replay.find(r=>r.source==="g06c"&&r.task_id===14);
 const s=page("A faster patch can return the wrong value",
   "A training patch for symbolic multiplication earned full credit while changing the answer for simple inputs",
   "This check compares an earlier training patch with the original library. It does not change any benchmark score.",true);
 label(s,"What the first examples missed",X,213,531,true);
 text(s,"Coverage finding",guard.original_hits+" of "+guard.original_examples,X,259,510,98,51,t.white,true);
 text(s,"Observed effect","The original examples simplified before reaching the edited lines. Passing them gave no evidence about the change.",X,385,496,184,19,t.clear);
 label(s,"A check that reaches the edit",646,213,566,true);
 text(s,"Executable expression",guard.example.call,646,275,565,90,18,t.white,true);
 text(s,"Observed result","Original     True\nPatched    False",646,375,565,97,22,t.sea,true);
 text(s,"Coverage after expansion",guard.expanded_hits+" of "+guard.expanded_examples+" expanded examples reached the relevant lines. "+guard.differences+" revealed a difference.",646,501,533,110,18,t.clear);
 notes(s,["The earlier code treated a symbolic value as a Boolean and could lose the distinction between false and unknown. This concrete counterexample also gets a definite true value wrong.",
          "The revised verifier varies expressions, suppresses automatic simplification where possible and checks line coverage in the original code. It compares values and exceptions across two clean processes.",
          "This diagnostic was motivated by a training failure. It cannot establish semantic equivalence for other inputs."],
          ["provenance/guard_replay.json, source g06c, training task 14. Run python3.13 -m diagnostics.guard_replay.",
           "provenance/training_checks.json and diagnostics/training_checks.py contain the separate hand-written probes."]);
}


{
 const a=perf.baseline,b=perf.frozen, p=perf.paired;
 const positive=sum(b.positive), distinct=b.tasks-b.positive_repeats[0];
 const title=p.delta>0?"The code score rose from "+fmt(a.mean,4)+" to "+fmt(b.mean,4):"The code score did not improve on the holdout";
 const s=page(title,"The frozen harness earned partial or full credit on "+positive+" of "+(b.tasks*b.repeats)+" attempts across "+distinct+" distinct workloads",
    "A task must run at least 1.10× faster and pass the covering tests to earn any credit. A score of 1 matches or exceeds the reference speedup.");
 const rows=[["Evaluation","Baseline","Frozen","Positive edits"]];
 for(let i=0;i<b.scores.length;i++)rows.push(["Run "+(i+1),fmt(a.scores[i],4),fmt(b.scores[i],4),b.positive[i]+" / "+b.tasks]);
 rows.push(["Mean",fmt(a.mean,4),fmt(b.mean,4),positive+" / "+(b.tasks*b.repeats)]);
 table(s,rows,[186,138,138,191],219,[55,...b.scores.map(()=>67),67],{focus:rows.length-1,accent:[2],size:17});
 const graded=(d.audits.perf_details??[]).filter(r=>r.run.startsWith("perf-"+d.perf.name+"-")&&r.status!=="no_patch");
 const newCount=graded.filter(r=>r.regraded>0).length;
 const attempted=graded.filter(r=>r.regraded!==undefined).length;
 const recheck=graded.length?"Repeating the tests on clean checkouts preserved "+newCount+" of "+attempted+" positive scores.":"No frozen patch was available for a fresh timing.";
 stack(s,769,435,[["Repeatability",b.positive_repeats.at(-1)+" of "+b.tasks+" workloads earned credit every time. The standard deviation of the run means was "+fmt(b.sd??0,4)+"."],["Independent timing",preview?"Regrading pending.":recheck]],211,204);
 text(s,"Paired interval","95% paired interval for the gain     "+p.ci95.map(v=>signed(v,4)).join(" to "),X,577,690,46,16,t.ink,true);
 notes(s,["The selected policy is "+version+". Each baseline and frozen run uses the same tasks, once each. The denominator includes timeouts, failed tests, no changes and marginal speedups.",
          "The point estimate is sensitive to individual tasks and local timing. The paired interval treats repeats of each task as a unit. It does not address generalization beyond SymPy.",
          "Inspect the workload rows and the separate regrading report to see which patches changed sides of the scoring threshold."],
         ["metrics.json, perf.splits.test and perf.groups. RESULTS.md, Performance by workload.",
          "provenance/perf_regrade.json, independent timing and tests for available patches."]);
}
{
 const behavior=d.audits.behavior_checks, symbolic=d.audits.symbolic_checks, result=symbolic.sensitivity;
 const s=page("Three passing edits changed program behavior",
   "All 14 positive attempts passed the original tests, but extra inputs exposed three errors",
   "These checks followed selection. The sensitivity calculation retains all 21 attempts and gives zero credit to the three affected edits.");
 const rows=[["Input","Original behavior","Edited behavior","Mismatches"],
             ["manualintegrate(x, y)","x × y","x² / 2","6 of 30"],
             ["Empty string or list","Returns 0","Raises ZeroDivisionError","2 of 62"],
             ["Singular matrix","Rejects the inverse","Returns an invalid matrix","2 of 7"]];
 table(s,rows,[299,271,362,212],197,[54,64,64,64],{size:16.5});
 label(s,"Extra checks",X,480,518);
 text(s,"Behavior test","The first "+integer(behavior.distinct_comparisons)+" comparisons exposed two faulty edits. Separate algebraic checks caught the matrix error.",X,521,523,108,17.5,t.slate);
 label(s,"Effect on the score",648,480,546);
 text(s,"Sensitivity","The mean falls to "+fmt(result.frozen.mean,4)+". The gain over baseline has a paired 95% interval of "+result.paired.ci95.map(x=>fmt(x,4)).join(" to ")+".",648,521,549,108,17.5,t.slate);
 notes(s,["The 14 scoring attempts contained 13 distinct task and patch pairs. There were eight differences across 894 initial comparisons. Discounting only those two failed attempts yields a mean of 0.2569.",
          "Integrating x with respect to y treats x as constant. The edit incorrectly treated x as the integration variable. Another edit divided by zero on an empty sequence.",
          "The recorded inverse matched after algebraic cancellation. Two additional singular matrices required an exception but returned invalid matrices. Two determinant edits matched on four seeded inputs apiece.",
          "The original 0.3277 measures the local benchmark. The adjustment shows sensitivity to the known errors. Other inputs might expose additional issues."],
         ["provenance/behavior_checks.json, tasks 12 and 13 in run two. provenance/symbolic_checks.json, task 16 in run three.",
          "core/snapshot.py, sensitivity_after_checks. RESULTS.md, Resolving the matrix comparisons."]);
}

{
 const s=page("When a training gain fails to transfer",
    "Training trials reduce wasted development runs, but a stronger training score cannot promote a candidate",
    "SQL pilots used 32 fixed training questions. Code pilots used all eight training tasks. The first development screen can only advance or reject a trial.");
 const p=d.pilots.perf, hist=d.perf.history;
 const chosen=["g03d","g04","g06f"].filter(k=>p[k]);
 const v=[["Code version","Training score","First dev score","Recorded decision"]];
 for(const g of chosen){
  const row=hist.find(x=>x.candidate===g);
  const first=row?.result?.frozen.scores[0];
  v.push([g,fmt(p[g].mean,4),first==null?"—":fmt(first,4),
     !row?(preview?"Pending":"Training only"):row.decision[0].toUpperCase()+row.decision.slice(1)]);
 }
 table(s,v,[250,257,272,365],198,[53,...chosen.map(()=>61)],{size:17,labels:[0,3]});
 label(s,"SQL search",X,475,497);
 const pilots=d.pilots.bird;
 const peak=Math.max(...Object.entries(pilots).filter(([g])=>/^g(07b|08|09|10|11|12)$/.test(g)).map(([,v])=>v.positive[0]));
 text(s,"SQL pilots","The best of six early alternatives solved "+peak+" of 32 questions. The incumbent solved "+pilots.g02.positive[0]+", so it stayed in place.",X,518,499,117,17.5,t.slate);
 label(s,"Code search",652,475,560);
 text(s,"Performance pilot","Candidate g03d improved on the training baseline of 0.1130. It scored below the development baseline of 0.1250 and was rejected.",652,518,550,116,17.5,t.slate);
 notes(s,["The training pilot can block promotion but cannot establish it. A policy generation can have several exploratory engine variants before its one development screen.",
          "The g04 screen used the single baseline run available at that time. Finishing the baseline repeats later cannot retrospectively change the screen.",
          "The request ledger includes interrupted attempts. Decisions only use complete recorded runs."],
         ["history/design-v3.json. history/perf/screens/g04.json. metrics.json, pilots and the decision histories.",
          "Use ./rsi inspect --bench perf --candidate g03d to inspect the measured rollback."]);
}
{
 const s=page("Why the second SQL decision changed",
   "The original one-run comparison rejected g02. A later rule change and a second run led to acceptance",
   "The revised rule first applied prospectively to performance g02 and SQL g07. Both early SQL decisions remain in the experiment history.");
 const compare=d.bird.history.find(r=>r.candidate==="g02"&&r.rejudged).result;
 const a=compare.baseline,b=compare.frozen,p=compare.paired;
 const v=[["Development evidence","g01","g02","Fixes","Losses"],
  ["First run",percent(a.scores[0]),percent(b.scores[0]),String(p.first_fixed),String(p.first_broken)],
  ["Both runs",percent(a.mean),percent(b.mean),String(p.stable_fixed)+" stable",String(p.stable_broken)+" stable"]];
 table(s,v,[356,167,167,224,230],200,[56,73,73],{focus:2,size:18});
 label(s,"Rule for later candidates",X,451,535);
 text(s,"Rule for gains","Require a gain of at least 0.02 and positive changes in at least 90% of paired bootstrap samples.",X,500,516,127,18,t.slate);
 label(s,"Regression check",650,451,553);
 text(s,"Guard explanation","Reject a change if stable losses exceed half the stable fixes. A stable change must hold across every repeat.",650,500,542,132,18,t.slate);
 notes(s,["Both g02 decisions are preserved. The first rejection and the later acceptance used different evidence and thresholds. The original rejection remains visible in the history.",
          "For the later rule, the first pass only screens. Confirmation uses two SQL development repeats or three performance repeats. A separate efficiency route requires at least a 30% cost reduction and at most 0.005 score loss. The stable-loss check applies to both routes.",
          "When the later rule is applied retrospectively, the original single g02 attempt fails screening. With the second runs added, "+percent(p.positive_share,2)+" of paired bootstrap draws favor g02. Candidate g04 had a smaller gain and fell short of the confirmation threshold."],
        ["history/bird/experiments.jsonl includes the original and reconsidered decisions. RESULTS.md applies the later rule to the earlier evidence.",
         "core/evidence.py, decision. history/design-v3.json records the numerical thresholds."]);
}
{
 const s=page("Recorded API spending totaled "+dollars(ledger.Total.cost,2),
   "The chart compares baseline and final costs per 1,000 attempts, including failures",
   "API cost is provider-reported. Wall time includes tool use and grading. The shared service and concurrent workers affect latency.");
 const groups=[d.transfer.splits.pooled,perf];
 const aa=groups.map(r=>1000*r.baseline.cost),bb=groups.map(r=>1000*r.frozen.cost);
 const max=5*Math.ceil(1.18*Math.max(...aa,...bb)/5);
 chart(s,pos(X,195,646,413),["SQL","Code"],[["Baseline",aa,t.grey],["Final",bb,t.teal]],"$0.00",max,max/5,
       "metrics.json. Mean cost for SQL including review and the SymPy workload, compared with the corresponding baselines. Amounts scale to 1,000 attempts.");
 const dev=ledger["Development, GLM"].cost+ledger["Development, Qwen"].cost;
 stack(s,755,453,[["Development",dollars(dev,2)+" covered GLM proposals, Qwen trials, interrupted requests and training checks."],
                  ["Evaluation",dollars(ledger.Total.cost-dev,2)+" included both baselines, frozen runs, "+dollars(d.transfer.provider_usd,2)+" for review and "+dollars(d.live_check.provider_usd,2)+" for the live check."]],207,209);
 notes(s,["The chart scales observed per-task costs to one thousand attempts for readability. Actual future costs can change.",
          "The complete recorded spend is "+dollars(ledger.Total.cost,4)+". The development ledger includes "+dollars(ledger["Development, GLM"].cost,4)+" for GLM and "+dollars(ledger["Development, Qwen"].cost,4)+" for Qwen.",
          "The first familiar SQL baseline tag includes 867 calls outside the scored trajectories. The total includes these charges. Per-attempt comparisons use only the retained suffix.",
          "One historical code-round estimate used a time window that also captured SQL work. Reconciliation by request tag gives $1.0777 for that round."],
         ["RESULTS.md, API accounting. provenance/ledger.jsonl holds the sanitized request ledger. core/accounting.py groups routes and roles."]);
}
{
 const s=page("What each attempt used",
   "Per-task averages include failures across all three runs of each public holdout",
   "Apple M4 Max, 14 logical CPUs, 36 GiB memory. Model serving hardware and energy use were unavailable.");
 const v=[["Task and version","Calls","Input tokens","Output tokens","Seconds","USD"]];
 for(const [label,r] of [["SQL",sql.pooled],["Code",perf]]){
   for(const key of ["baseline","frozen"]){
     const a=r[key];
     v.push([label+" "+(key==="frozen"&&label==="SQL"?"original":key),fmt(a.calls,2),integer(a.prompt_tokens),integer(a.completion_tokens),fmt(a.wall_seconds,1),dollars(a.cost,5)]);
   }
 }
 if(d.transfer){
   const a=d.transfer.splits.pooled.frozen;
   v.splice(3,0,["SQL reviewed",fmt(a.calls,2),integer(a.prompt_tokens),integer(a.completion_tokens),fmt(a.wall_seconds,1),dollars(a.cost,5)]);
 }
 table(s,v,[239,117,208,228,163,189],202,[54,...v.slice(1).map(()=>59)],{size:16.5});
 text(s,"Time caveat","Reviewed SQL includes the original answer’s time and cost once, plus the review.",X,579,BW,59,18,t.slate);
 notes(s,["The SQL workflow adds descriptive metadata and reserves a final turn. Both affect token usage. The performance workflow spends local CPU time profiling and checking code.",
          "Call counts refer to logical executor requests. Billed provider attempts, including retries, appear in a separate ledger.",
          "The project used the OpenRouter routes in the submitted configuration. The live check averaged 36.5 seconds and $0.00703 per attempt on a subset of nine questions."],
         ["metrics.json, bird.splits.pooled and perf.splits.test. RESULTS.md reports a breakdown for both SQL subsets."]);
}
{
 const s=page("How to reproduce the evidence",
   "The offline demo, decision history and score replay work without credentials or benchmark downloads",
   "New model runs require the prepared data and a configured account. The live command writes a separate run directory.",true);
 const items=[
  ["./rsi demo --review","Use scripted replies with the frozen solver. SQLite shows why averaging by loan gives 200 pages, while averaging by book gives 250."],
  ["./rsi inspect --bench bird","Inspect the two development passes that selected g17. Add --candidate g02 to revisit the original decisions."],
  ["./rsi replay","Verify the frozen code, reconstruct task-level results and compare paired uncertainty, token use and recorded charges."]
 ];
 for(const [j,[cmd,detail]] of items.entries()){
  const y=214+138*j;
  text(s,"Command "+j,cmd,X,y+1,425,92,20,t.sea,true);
  text(s,"Purpose "+j,detail,523,y,685,116,18,t.white);
 }
 text(s,"Live reproduction","Live evaluation       ./rsi final --bench all --fresh",X,598,1120,39,16,t.clear,true);
 notes(s,["The short demo uses three scripted tool calls and two borrowed books. The longer ./rsi demo also covers a failed submission, a real training query and the rejected change. Replay verifies the recorded evidence without calling either model.",
          "For an optional live evaluation, first use setup_data.sh and configure the API key as described in the README. The improvement model stays out of the final run.",
          "The original agent improved primarily on familiar databases. The reviewer helped on the three reserved databases. The next test of transfer needs independent databases and more libraries."],
         ["README.md and GUIDE.md. Inspect core/demo.py, core/inspect_round.py, core/snapshot.py and core/final.py."]);
}


const candidatePath=path.join(stage,"candidate.pptx");
const finalPath=path.join(out,"slides.pptx");
const requirements={requiredNativeTableOwnerSlides:tableOwners,requiredNativeChartOwnerSlides:chartOwners};
await (await PresentationFile.exportPptx(pres)).save(candidatePath);
await fs.writeFile(path.join(stage,"notes.json"),JSON.stringify(notesLog,null,1));
const parts=execFileSync(RUNTIME_PYTHON,["-c","import sys, zipfile, re; print('\\n'.join(x for x in zipfile.ZipFile(sys.argv[1]).namelist() if re.fullmatch('ppt/(?:slides/)?charts/chart[0-9]+[.]xml', x)))",candidatePath],{encoding:"utf8"}).trim().split("\n").filter(Boolean);
assert.equal(parts.length,sources.length);
assert.equal(notesLog.length,pres.slides.items.length);
const chartSources=Object.fromEntries(parts.map((p,i)=>[p,sources[i]]));
const withSources=path.join(stage,"draft-with-sources.pptx");
const helperPath=path.join(path.dirname(path.resolve(process.argv[1])),"chart-source.py");
execFileSync(RUNTIME_PYTHON,[helperPath,candidatePath,withSources,JSON.stringify(chartSources),font]);
const result=await finalizePresentation({
  ...requirements,workspaceDir,candidatePath:withSources,finalPath,
  pythonExecutable:RUNTIME_PYTHON,
  integrityValidatorPath:path.join(TOOLS_DIR,"inspect_presentation_package_integrity.py"),
  layoutValidatorPath:path.join(TOOLS_DIR,"inspect_presentation_layout_geometry.py"),
  layoutArgs:["--expected-slide-size-emu","12192000,6858000","--validate-bullet-geometry",
     ...tableOwners.flatMap(n=>["--require-native-table-slide",String(n)])],
  fontPolicy,verifyArtifactToolImport:true,
  receiptPath:path.join(stage,"receipt.json")
});
console.log("Created",finalPath,"slides",pres.slides.items.length,"tables",tableOwners,"charts",chartOwners);

