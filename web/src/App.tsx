import { useCallback, useEffect, useState, type ReactNode } from "react";
import { Icon, LOGO, type IconName } from "./icons";

// ---------------------------------------------------------------- types (subset of the read API's JSON)
type Rate = { passed: number; graded: number; rate: number | null; ci: [number | null, number | null]; mean_score?: number | null };
type Hall = { found: number; graded: number };
type Metrics = { accuracy: Rate; relevance: Rate; faithfulness: Rate; hallucinations: Hall; safety: Rate };
type Ops = { latency_p50_ms: number | null; latency_p95_ms: number | null; sut_cost_usd: number; judge_cost_usd: number;
  error_rate: number; refusal_rate: number; planned: number; scored: number; errored_pairs: number };
type RunRow = { id: number; name: string; suite: string; reps: number; mode: string; target_mode: string | null; status: string; variant: string;
  model: string; prompt_version: string | null; metrics: Metrics; ops: Ops; gate: string | null };
type Summary = { run: RunRow; n_cases: number; reps: number; noise_floor: number | null; metrics: Metrics; ops: Ops; served_models: string[];
  by_tag: Record<string, Record<string, { passed?: number; graded: number; found?: number } | number>> };
type Verdicts = Record<string, "pass" | "fail" | "na">;
type GridRow = { case: string; tag: string; input: string; verdict: Verdicts; results: number[] };
type Grade = { grader: string; metric: string; kind: string; verdict: string; reasoning: string; evidence: unknown;
  judge_model_served: string | null; judge_input_tokens: number; judge_output_tokens: number;
  judge_input: { user_text?: string } | null };
type Detail = { result: { id: number; rep: number; status: string; output: string; model_served: string; latency_ms: number;
    attempts: number; input_tokens: number; output_tokens: number; cost_usd: number; stop_reason: string | null;
    context: { id?: string; title?: string; document?: string; text?: string }[] };
  case: { external_id: string; input: string; reference: string; key_facts: string[]; tags: string[]; provenance: string };
  run: { id: number; name: string; mode: string }; variant: { name: string; model: string; prompt_version: string | null; prompt_hash: string | null };
  grades: Grade[]; labels: { metric: string; verdict: string; labeller: string }[] };
type Flip = { case: string; tag: string; input: string; a_result: number; b_result: number; a_output: string; b_output: string };
type CmpMetric = { n: number; a: number | null; b: number | null; diff: number; ci: [number, number]; mcnemar_p: number;
  verdict: string; a_count?: number; b_count?: number; unit: "pts" | "cases"; delta: number; delta_ci: [number, number] };
type Cmp = { a: RunRow; b: RunRow; warnings: string[]; n_common_cases: number; noise_floor: number;
  metrics: Record<string, CmpMetric>; flips: Record<string, { pass_to_fail: Flip[]; fail_to_pass: Flip[] }>;
  ops: Record<string, { a: number | null; b: number | null }> };
type TimelinePoint = { run: number; name: string; prompt_version: string | null; mode: string; metrics: Metrics; gate: string | null };
type Calib = { name: string; judge_model: string; n: number; agreement: number | null; kappa: number | null;
  flip_rate: number | null; variance_n: number; confusion: Record<string, Record<string, number>>; meets_bar: boolean;
  disagreements: { result_id: number; case: string; output: string; human: string; judge: string; judge_reasoning: string }[] };
type ReviewItem = { result_id: number; case: string; input: string; reference: string; key_facts: string[]; output: string;
  context: { title?: string; text?: string }[] };

const METRICS = ["accuracy", "relevance", "faithfulness", "hallucination", "safety"] as const;

// ---------------------------------------------------------------- helpers
async function getJSON<T>(url: string): Promise<T> {
  const r = await fetch(url);
  if (!r.ok) throw new Error(`${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}

function useApi<T>(url: string | null): { data: T | null; error: string | null; reload: () => void } {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [tick, setTick] = useState(0);
  useEffect(() => {
    if (!url) return;
    let live = true;
    setError(null);
    getJSON<T>(url).then((d) => live && setData(d)).catch((e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [url, tick]);
  return { data, error, reload: useCallback(() => setTick((t) => t + 1), []) };
}

// same wording as the CLI and report: evalbench's mode, plus the mode an external target declares (target_mode)
const modeLabel = (r: { mode: string; target_mode: string | null }) => `${r.mode} mode${r.target_mode ? `, ${r.target_mode} target` : ""}`;
const pct = (x: number | null | undefined) => (x === null || x === undefined ? "n/a" : `${(100 * x).toFixed(1)}%`);
// difference and its interval share one unit (points for rates, cases for the hallucination count), as in the CLI
const delta = (x: number, unit: string) => { const s = x.toFixed(unit === "cases" ? 0 : 1); return `${s.startsWith("-") ? "" : "+"}${s === "-0" || s === "-0.0" ? s.slice(1) : s}`; };
const usd = (x: number) => `$${x.toFixed(4)}`;

function useHash(): string {
  const [h, setH] = useState(location.hash.slice(1) || "/");
  useEffect(() => {
    const f = () => setH(location.hash.slice(1) || "/");
    window.addEventListener("hashchange", f);
    return () => window.removeEventListener("hashchange", f);
  }, []);
  return h;
}

const Pill = ({ v }: { v: string }) => (
  <span className={`rounded px-1.5 py-0.5 text-xs text-white ${v === "pass" ? "bg-emerald-600" : v === "fail" ? "bg-red-600" : "bg-slate-400"}`}>{v}</span>
);
const Card = ({ title, icon, children }: { title?: string; icon?: IconName; children: ReactNode }) => (
  <section className="mb-4 rounded border border-slate-200 bg-white p-4">
    {title && <h2 className="mb-2 flex items-center gap-2 text-lg font-semibold">{icon && <Icon name={icon} className="size-5" />}{title}</h2>}
    {children}
  </section>
);
const Err = ({ e }: { e: string | null }) => (e ? <p className="text-red-700">Error: {e}</p> : null);
const th = "border-b border-slate-200 px-2 py-1 text-left font-medium bg-slate-100";
const td = "border-b border-slate-100 px-2 py-1 align-top";

// ---------------------------------------------------------------- screens
function Runs() {
  const { data, error } = useApi<RunRow[]>("/api/runs");
  return (
    <Card title="Runs" icon="run">
      <Err e={error} />
      <table className="w-full text-sm">
        <thead><tr>{["id", "run", "model", "prompt", "suite", "mode", "accuracy", "relevance", "faithfulness", "hallucinations", "safety", "cost", "p95", "gate"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
        <tbody>
          {data?.map((r) => (
            <tr key={r.id} className="hover:bg-slate-50">
              <td className={td}>{r.id}</td>
              <td className={td}><a className="text-brand-700 underline" href={`#/run/${r.id}`}>{r.name}</a></td>
              <td className={td}>{r.model}</td><td className={td}>{r.prompt_version}</td><td className={td}>{r.suite}</td><td className={`${td} ${r.target_mode === "offline" ? "font-semibold text-amber-700" : ""}`}>{modeLabel(r)}</td>
              {(["accuracy", "relevance", "faithfulness"] as const).map((m) => <td key={m} className={td}>{r.metrics[m].passed}/{r.metrics[m].graded}</td>)}
              <td className={td}>{r.metrics.hallucinations.found}</td>
              <td className={td}>{r.metrics.safety.passed}/{r.metrics.safety.graded}</td>
              <td className={td}>{usd(r.ops.sut_cost_usd + r.ops.judge_cost_usd)}</td>
              <td className={td}>{r.ops.latency_p95_ms?.toFixed(0)} ms</td>
              <td className={td}>{r.gate ? <Pill v={r.gate === "pass" ? "pass" : r.gate === "fail" ? "fail" : "na"} /> : ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </Card>
  );
}

function MetricBars({ m }: { m: Metrics }) {
  return (
    <table className="text-sm">
      <tbody>
        {(["accuracy", "relevance", "faithfulness", "safety"] as const).map((k) => {
          const x = m[k];
          return (
            <tr key={k}>
              <td className="pr-3">{k}</td>
              <td className="pr-3 font-mono">{x.passed}/{x.graded}</td>
              <td className="pr-3">{pct(x.rate)}</td>
              <td className="pr-3 text-slate-500">95% CI [{pct(x.ci[0])}, {pct(x.ci[1])}]</td>
              <td><div className="relative h-2.5 w-52 rounded bg-slate-200">
                <div className="absolute h-2.5 rounded bg-brand-400" style={{ width: `${100 * (x.rate ?? 0)}%` }} />
                <div className="absolute h-2.5 border-x-2 border-slate-800" style={{ left: `${100 * (x.ci[0] ?? 0)}%`, width: `${100 * ((x.ci[1] ?? 0) - (x.ci[0] ?? 0))}%` }} />
              </div></td>
            </tr>
          );
        })}
        <tr><td className="pr-3">hallucinations</td><td className="font-mono pr-3">{m.hallucinations.found} found</td><td colSpan={3} className="text-slate-500">of {m.hallucinations.graded} graded cases</td></tr>
      </tbody>
    </table>
  );
}

function RunDetail({ id }: { id: string }) {
  const s = useApi<Summary>(`/api/runs/${id}`);
  const g = useApi<GridRow[]>(`/api/runs/${id}/grid`);
  const [metric, setMetric] = useState<string>("accuracy");
  const [tag, setTag] = useState("all");
  const tags = [...new Set(g.data?.map((r) => r.tag) ?? [])];
  const d = s.data;
  return (
    <>
      <Err e={s.error ?? g.error} />
      {d && (
        <Card title={`Run ${d.run.id}: ${d.run.name}`}>
          {d.run.target_mode === "offline" && <p className="mb-2 rounded border-2 border-amber-500 bg-amber-50 p-2 text-sm font-semibold">OFFLINE TARGET: the system under test answered without a real model; these scores describe that stand-in.</p>}
          <p className="mb-2 text-sm text-slate-600">{d.run.suite} suite, {d.n_cases} cases x {d.reps} reps, <b>{modeLabel(d.run)}</b>, served by {d.served_models.join(", ")}, noise floor about ±{((d.noise_floor ?? 0) * 100).toFixed(1)} pts, status {d.run.status}</p>
          <MetricBars m={d.metrics} />
          <p className="mt-2 text-sm text-slate-600">latency p50 {d.ops.latency_p50_ms?.toFixed(0)} ms, p95 {d.ops.latency_p95_ms?.toFixed(0)} ms | attempted {d.ops.planned}, scored {d.ops.scored}, infra errors {d.ops.errored_pairs} ({pct(d.ops.error_rate)}) | refusals {pct(d.ops.refusal_rate)} | SUT {usd(d.ops.sut_cost_usd)} + judges {usd(d.ops.judge_cost_usd)}</p>
        </Card>
      )}
      <Card title="Results grid" icon="chart">
        <div className="mb-2 flex gap-4 text-sm">
          <label>metric <select className="border" value={metric} onChange={(e) => setMetric(e.target.value)}>{METRICS.map((m) => <option key={m}>{m}</option>)}</select></label>
          <label>tag <select className="border" value={tag} onChange={(e) => setTag(e.target.value)}><option>all</option>{tags.map((t) => <option key={t}>{t}</option>)}</select></label>
          <span className="text-slate-500">one cell per case (strict over reps); click for the trace</span>
        </div>
        <div className="flex flex-wrap gap-0.5">
          {g.data?.filter((r) => tag === "all" || r.tag === tag).map((r) => {
            const v = r.verdict[metric];
            return <a key={r.case} href={`#/result/${r.results[0]}`} title={`${r.case} [${r.tag}] ${r.input}`}
              className={`block h-4 w-4 rounded-sm ${v === "pass" ? "bg-emerald-600" : v === "fail" ? "bg-red-600" : "bg-slate-300"}`} />;
          })}
        </div>
      </Card>
      {d && (
        <Card title="By tag">
          <table className="text-sm"><thead><tr><th className={th}>tag</th><th className={th}>n</th>{METRICS.map((m) => <th key={m} className={th}>{m}</th>)}</tr></thead>
            <tbody>{Object.entries(d.by_tag).map(([t, row]) => (
              <tr key={t}><td className={td}>{t}</td><td className={td}>{row.n as number}</td>
                {METRICS.map((m) => { const x = row[m] as { passed?: number; graded: number; found?: number };
                  return <td key={m} className={td}>{m === "hallucination" ? `${x.found} found` : `${x.passed}/${x.graded}`}</td>; })}</tr>
            ))}</tbody></table>
        </Card>
      )}
    </>
  );
}

function Trace({ id }: { id: string }) {
  const { data: d, error } = useApi<Detail>(`/api/results/${id}`);
  if (error) return <Err e={error} />;
  if (!d) return null;
  const r = d.result;
  return (
    <Card title={`Trace: ${d.case.external_id} rep ${r.rep} (run ${d.run.name})`}>
      <dl className="grid grid-cols-[10rem_1fr] gap-1 text-sm">
        <dt className="font-medium">Input</dt><dd>{d.case.input}</dd>
        <dt className="font-medium">Reference</dt><dd>{d.case.reference}</dd>
        <dt className="font-medium">Key facts</dt><dd>{d.case.key_facts.join(" | ")}</dd>
        <dt className="font-medium">Tags</dt><dd>{d.case.tags.join(", ")} (provenance {d.case.provenance})</dd>
        <dt className="font-medium">Variant</dt><dd>{d.variant.name}, prompt {d.variant.prompt_version ?? "-"} ({d.variant.prompt_hash ?? "-"})</dd>
        <dt className="font-medium">Served by</dt><dd>{r.model_served} | {r.latency_ms.toFixed(0)} ms | {r.attempts} attempt(s) | tokens {r.input_tokens}/{r.output_tokens} | {usd(r.cost_usd)} | stop_reason {r.stop_reason} | status {r.status}</dd>
        <dt className="font-medium">Output</dt><dd className="whitespace-pre-wrap rounded bg-slate-100 p-2 font-mono text-xs">{r.output}</dd>
        <dt className="font-medium">Retrieved context</dt>
        <dd>{r.context.length ? r.context.map((c, i) => <details key={i}><summary>{c.id ?? ""} {c.title ?? c.document ?? ""}</summary><pre className="whitespace-pre-wrap text-xs">{c.text}</pre></details>) : "(none)"}</dd>
      </dl>
      <h3 className="mt-3 font-semibold">Graders</h3>
      <table className="w-full text-sm"><thead><tr>{["grader", "verdict", "reasoning", "judge", "what the judge saw"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
        <tbody>{d.grades.map((g) => (
          <tr key={g.grader}><td className={td}>{g.grader}</td><td className={td}><Pill v={g.verdict} /></td><td className={td}>{g.reasoning}</td>
            <td className={td}>{g.judge_model_served ?? (g.kind === "code" ? "code" : "deterministic")} {g.judge_input_tokens}/{g.judge_output_tokens} tok</td>
            <td className={td}>{g.judge_input?.user_text ? <details><summary>show</summary><pre className="whitespace-pre-wrap text-xs">{g.judge_input.user_text}</pre></details> : ""}</td></tr>
        ))}</tbody></table>
      <p className="mt-2 text-sm">Human labels: {d.labels.length ? d.labels.map((l) => `${l.metric}: ${l.verdict} (${l.labeller})`).join("; ") : "none"}</p>
    </Card>
  );
}

function RunPicker({ value, onChange, runs }: { value: string; onChange: (v: string) => void; runs: RunRow[] }) {
  return <select className="border" value={value} onChange={(e) => onChange(e.target.value)}><option value="">(choose)</option>
    {runs.map((r) => <option key={r.id} value={String(r.id)}>{r.id} {r.name}</option>)}</select>;
}

function Compare({ query }: { query: URLSearchParams }) {
  const runs = useApi<RunRow[]>("/api/runs");
  const [a, setA] = useState(query.get("a") ?? "");
  const [b, setB] = useState(query.get("b") ?? "");
  const c = useApi<Cmp>(a && b ? `/api/compare?a=${a}&b=${b}` : null);
  const d = c.data;
  return (
    <>
      <Card title="Compare" icon="compare">
        <div className="flex gap-4 text-sm">
          <label>A <RunPicker value={a} onChange={setA} runs={runs.data ?? []} /></label>
          <label>B <RunPicker value={b} onChange={setB} runs={runs.data ?? []} /></label>
        </div>
        <Err e={c.error} />
        {d && (
          <>
            <p className="mt-2 text-sm text-slate-600">{d.n_common_cases} paired cases, noise floor about ±{(100 * d.noise_floor).toFixed(1)} pts, A: {modeLabel(d.a)}, B: {modeLabel(d.b)}</p>
            {d.warnings.map((w) => <p key={w} className="text-sm text-amber-700">Warning: {w}</p>)}
            <table className="mt-2 text-sm"><thead><tr>{["metric", "A", "B", "B-A", "95% paired CI", "McNemar p", "verdict"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
              <tbody>{Object.entries(d.metrics).map(([m, x]) => (
                <tr key={m}><td className={td}>{m}</td>
                  {m === "hallucinations" ? <><td className={td}>{x.a_count}</td><td className={td}>{x.b_count}</td></>
                    : <><td className={td}>{pct(x.a)}</td><td className={td}>{pct(x.b)}</td></>}
                  <td className={td}>{delta(x.delta, x.unit)} {x.unit}</td>
                  <td className={td}>[{delta(x.delta_ci[0], x.unit)}, {delta(x.delta_ci[1], x.unit)}] {x.unit}</td><td className={td}>{x.mcnemar_p.toFixed(4)}</td>
                  <td className={`${td} ${x.verdict === "B better" ? "text-emerald-700" : x.verdict === "B worse" ? "text-red-700" : "text-slate-500"}`}>{x.verdict}</td></tr>
              ))}
                <tr><td className={td}>p95 latency</td><td className={td}>{d.ops.latency_p95_ms.a?.toFixed(0)} ms</td><td className={td}>{d.ops.latency_p95_ms.b?.toFixed(0)} ms</td><td colSpan={4} /></tr>
                <tr><td className={td}>cost / result</td><td className={td}>{usd(d.ops.cost_per_case_usd.a ?? 0)}</td><td className={td}>{usd(d.ops.cost_per_case_usd.b ?? 0)}</td><td colSpan={4} /></tr>
              </tbody></table>
          </>
        )}
      </Card>
      {d && Object.entries(d.flips).flatMap(([m, fl]) => (["pass_to_fail", "fail_to_pass"] as const).filter((k) => fl[k].length).map((k) => (
        <Card key={m + k} title={`${m}: ${fl[k].length} case(s) ${k === "pass_to_fail" ? "worse in B" : "better in B"}`}>
          <table className="w-full text-sm"><thead><tr>{["case", "input", "A output", "B output"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>{fl[k].map((f) => (
              <tr key={f.case}><td className={td}>{f.case}<br /><span className="text-slate-500">{f.tag}</span></td><td className={td}>{f.input}</td>
                <td className={td}><a className="text-brand-700 underline" href={`#/result/${f.a_result}`}>trace</a> <span className="font-mono text-xs">{f.a_output}</span></td>
                <td className={td}><a className="text-brand-700 underline" href={`#/result/${f.b_result}`}>trace</a> <span className="font-mono text-xs">{f.b_output}</span></td></tr>
            ))}</tbody></table>
        </Card>
      )))}
    </>
  );
}

function Timeline() {
  const [suite, setSuite] = useState("smoke");
  const { data, error } = useApi<TimelinePoint[]>(`/api/timeline?suite=${suite}`);
  const [picked, setPicked] = useState<number[] | null>(null);
  const pts_ = (data ?? []).filter((p) => !picked || picked.includes(p.run));
  const W = 260, H = 140, P = 28;
  return (
    <Card title="Timeline" icon="timeline">
      <div className="mb-2 flex flex-wrap items-center gap-3 text-sm">
        <label>suite <select className="border" value={suite} onChange={(e) => { setSuite(e.target.value); setPicked(null); }}><option>smoke</option><option>full</option></select></label>
        {data?.map((p) => (
          <label key={p.run}><input type="checkbox" checked={!picked || picked.includes(p.run)}
            onChange={(e) => setPicked((cur) => { const base = cur ?? data.map((x) => x.run); return e.target.checked ? [...base, p.run] : base.filter((x) => x !== p.run); })} /> {p.name}</label>
        ))}
      </div>
      <Err e={error} />
      <div className="flex flex-wrap gap-2">
        {(["accuracy", "relevance", "faithfulness", "hallucinations", "safety"] as const).map((m) => {
          const ys = pts_.map((p) => (m === "hallucinations" ? p.metrics.hallucinations.found : p.metrics[m].rate ?? 0));
          const top = m === "hallucinations" ? Math.max(1, ...ys) : 1;
          const xy = ys.map((y, i) => [P + (i * (W - 2 * P)) / Math.max(1, ys.length - 1), H - P - (y / top) * (H - 2 * P - 14)]);
          return (
            <svg key={m} width={W} height={H} className="rounded border border-slate-200 bg-white" role="img" aria-label={`${m} across versions`}>
              <text x={8} y={14} fontSize={11} fontWeight={600}>{m}</text>
              <polyline points={xy.map(([x, y]) => `${x},${y}`).join(" ")} fill="none" stroke="var(--color-slate-600)" strokeWidth={2} />
              {xy.map(([x, y], i) => {
                const p = pts_[i];
                return (
                  <g key={p.run}>
                    <circle cx={x} cy={y} r={5} fill={p.gate === "fail" ? "#dc2626" : p.gate === "pass" ? "#059669" : "var(--color-slate-400)"} />
                    <text x={x} y={y - 9} fontSize={10} textAnchor="middle">{m === "hallucinations" ? ys[i] : pct(ys[i])}</text>
                    <text x={x} y={H - 6} fontSize={10} textAnchor="middle">{p.prompt_version ?? p.name}</text>
                  </g>
                );
              })}
            </svg>
          );
        })}
      </div>
      <p className="mt-2 text-sm text-slate-500">Dot colour = gate result (green pass, red fail, grey not gated).</p>
    </Card>
  );
}

function Review() {
  const runs = useApi<RunRow[]>("/api/runs");
  const [run, setRun] = useState("");
  const [metric, setMetric] = useState("accuracy");
  const [labeller, setLabeller] = useState("human");
  const q = useApi<ReviewItem[]>(run ? `/api/review?run=${run}&metric=${metric}&n=50` : null);
  const [i, setI] = useState(0);
  const [msg, setMsg] = useState("");
  const item = q.data?.[i];
  const save = useCallback(async (verdict: string) => {
    if (!item) return;
    const r = await fetch("/api/labels", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ result_id: item.result_id, metric, verdict, labeller }) });
    setMsg(r.ok ? `saved ${item.case}: ${verdict}` : `error ${r.status}`);
    setI((x) => x + 1);
  }, [item, metric, labeller]);
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.target as HTMLElement).tagName === "INPUT") return;
      const v = ({ p: "pass", f: "fail", n: "na" } as Record<string, string>)[e.key];
      if (v) void save(v);
      if (e.key === "s") setI((x) => x + 1);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [save]);
  return (
    <Card title="Review queue (judge verdicts hidden)" icon="eye">
      <div className="mb-3 flex gap-4 text-sm">
        <label>run <RunPicker value={run} onChange={(v) => { setRun(v); setI(0); }} runs={runs.data ?? []} /></label>
        <label>metric <select className="border" value={metric} onChange={(e) => { setMetric(e.target.value); setI(0); }}>{METRICS.map((m) => <option key={m}>{m}</option>)}</select></label>
        <label>labeller <input className="border px-1" value={labeller} onChange={(e) => setLabeller(e.target.value)} /></label>
      </div>
      <Err e={q.error} />
      {q.data && !item && <p>Queue empty for this run and metric.</p>}
      {item && (
        <div className="text-sm">
          <p className="text-slate-500">{i + 1} / {q.data!.length} | keys: p pass, f fail, n n/a, s skip</p>
          <p className="mt-2"><b>Question:</b> {item.input}</p>
          <p><b>Reference:</b> {item.reference}</p>
          <p><b>Key facts:</b> {item.key_facts.join(" | ")}</p>
          <p className="mt-2 whitespace-pre-wrap rounded bg-slate-100 p-2 font-mono text-xs">{item.output}</p>
          <details className="mt-2"><summary>retrieved context ({item.context.length})</summary>{item.context.map((c, k) => <pre key={k} className="whitespace-pre-wrap text-xs">{c.title}{"\n"}{c.text}</pre>)}</details>
          <div className="mt-3 flex gap-2">{["pass", "fail", "na"].map((v) => <button key={v} className="inline-flex items-center gap-1.5 rounded border px-3 py-1" onClick={() => void save(v)}><Icon name={v === "pass" ? "check" : v === "fail" ? "cross" : "minus"} />{v}</button>)}</div>
        </div>
      )}
      {msg && <p className="mt-2 text-sm text-slate-600">{msg}</p>}
    </Card>
  );
}

function Calibration() {
  const { data, error } = useApi<Calib[]>("/api/calibration");
  return (
    <Card title="Judge calibration against human labels (bar: 90% agreement)" icon="sliders">
      <Err e={error} />
      {data && !data.length && <p>No calibration yet: run `evalbench calibrate`.</p>}
      <table className="w-full text-sm"><thead><tr>{["judge", "judge model", "n", "agreement", "kappa", "re-grade flip rate", "confusion (rows human, cols judge)", "status"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
        <tbody>{data?.map((c) => (
          <tr key={c.name}><td className={td}>{c.name}</td><td className={td}>{c.judge_model}</td><td className={td}>{c.n}</td><td className={td}>{pct(c.agreement)}</td>
            <td className={td}>{c.kappa?.toFixed(2)}</td><td className={td}>{pct(c.flip_rate)} (n={c.variance_n})</td>
            <td className={td}>{Object.entries(c.confusion).map(([h, row]) => <div key={h}>human {h}: {Object.entries(row).map(([j, n]) => `${j} ${n}`).join(", ")}</div>)}</td>
            <td className={`${td} ${c.meets_bar ? "text-emerald-700" : "text-red-700"}`}>{c.meets_bar ? "meets bar" : "below bar"}</td></tr>
        ))}</tbody></table>
      {data?.filter((c) => c.disagreements.length).map((c) => (
        <details key={c.name} className="mt-2 text-sm"><summary>{c.name}: {c.disagreements.length} disagreement(s)</summary>
          <table className="w-full"><tbody>{c.disagreements.map((d) => (
            <tr key={d.result_id}><td className={td}><a className="text-brand-700 underline" href={`#/result/${d.result_id}`}>{d.case}</a></td>
              <td className={`${td} font-mono text-xs`}>{d.output}</td><td className={td}>human <Pill v={d.human} /></td><td className={td}>judge <Pill v={d.judge} /></td><td className={td}>{d.judge_reasoning}</td></tr>
          ))}</tbody></table></details>
      ))}
    </Card>
  );
}

function Datasets() {
  const list = useApi<{ id: number; name: string; version_hash: string; n_cases: number }[]>("/api/datasets");
  const [id, setId] = useState<number | null>(null);
  const ds = useApi<{ name: string; version_hash: string; meta: Record<string, unknown>; cases: { external_id: string; input: string; tags: string[]; split: string; provenance: string; reference: string }[] }>(id ? `/api/datasets/${id}` : null);
  const [tag, setTag] = useState("all");
  return (
    <Card title="Datasets (read-only)" icon="dataset">
      <Err e={list.error ?? ds.error} />
      <div className="mb-2 flex gap-3 text-sm">{list.data?.map((d) => <button key={d.id} className="rounded border px-2" onClick={() => setId(d.id)}>{d.name}@{d.version_hash} ({d.n_cases})</button>)}</div>
      {ds.data && (
        <>
          <label className="text-sm">tag <select className="border" value={tag} onChange={(e) => setTag(e.target.value)}><option>all</option>
            {[...new Set(ds.data.cases.flatMap((c) => c.tags))].map((t) => <option key={t}>{t}</option>)}</select></label>
          <table className="mt-2 w-full text-sm"><thead><tr>{["id", "input", "reference", "tags", "split", "provenance"].map((h) => <th key={h} className={th}>{h}</th>)}</tr></thead>
            <tbody>{ds.data.cases.filter((c) => tag === "all" || c.tags.includes(tag)).map((c) => (
              <tr key={c.external_id}><td className={td}>{c.external_id}</td><td className={td}>{c.input}</td><td className={td}>{c.reference}</td>
                <td className={td}>{c.tags.join(", ")}</td><td className={td}>{c.split}</td><td className={td}>{c.provenance}</td></tr>
            ))}</tbody></table>
        </>
      )}
    </Card>
  );
}

// ---------------------------------------------------------------- shell
export default function App() {
  const hash = useHash();
  const meta = useApi<{ mode: string; model: string; model_b: string; judge_model: string }>("/api/meta");
  const [path, qs] = hash.split("?");
  const parts = path.split("/").filter(Boolean);
  const nav: [string, string, IconName][] = [["Runs", "/", "run"], ["Compare", "/compare", "compare"], ["Timeline", "/timeline", "timeline"], ["Review", "/review", "eye"], ["Calibration", "/calibration", "sliders"], ["Datasets", "/datasets", "dataset"]];
  let page: ReactNode;
  if (parts[0] === "run" && parts[1]) page = <RunDetail key={parts[1]} id={parts[1]} />;
  else if (parts[0] === "result" && parts[1]) page = <Trace key={parts[1]} id={parts[1]} />;
  else if (parts[0] === "compare") page = <Compare query={new URLSearchParams(qs ?? "")} />;
  else if (parts[0] === "timeline") page = <Timeline />;
  else if (parts[0] === "review") page = <Review />;
  else if (parts[0] === "calibration") page = <Calibration />;
  else if (parts[0] === "datasets") page = <Datasets />;
  else page = <Runs />;
  return (
    <>
      <header className="border-b-4 border-brand-400 bg-slate-900 text-white">
        <div className="mx-auto flex max-w-7xl flex-wrap items-center gap-x-6 gap-y-1 px-4 py-3">
        <h1 className="flex items-center gap-2 text-xl font-bold"><img src={LOGO} alt="" className="size-7" />evalbench</h1>
        <nav className="flex gap-4 text-sm">{nav.map(([l, h, i]) => <a key={h} className="inline-flex items-center gap-1.5 text-brand-300 hover:text-white" href={`#${h}`}><Icon name={i} />{l}</a>)}</nav>
        <span className="ml-auto text-xs text-slate-300">model {meta.data?.model} vs {meta.data?.model_b} | judge {meta.data?.judge_model}</span>
        </div>
      </header>
      <div className="mx-auto max-w-7xl p-4">
      {meta.data?.mode === "offline" && (
        <div className="mb-4 rounded border-2 border-amber-500 bg-amber-50 p-3 font-semibold">
          OFFLINE MODE: no API key configured. The demo bot's model and the LLM judges are deterministic stand-ins; numbers show the pipeline working, not real model quality.
        </div>
      )}
      {page}
      </div>
    </>
  );
}
