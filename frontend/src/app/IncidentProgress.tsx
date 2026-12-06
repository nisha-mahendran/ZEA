const PHASES = [
  "DETECT",
  "GROUP",
  "GATHER",
  "HYPOTHESIZE",
  "INVESTIGATE",
  "EXPERIMENT",
  "DIAGNOSE",
  "REMEDIATE",
  "VERIFY",
  "AWAIT_APPROVAL",
  "RESOLVE",
  "REPORT",
];

type Transition = {
  from?: unknown;
  to?: unknown;
};

function label(phase: string): string {
  return phase.replaceAll("_", " ");
}

export default function IncidentProgress({
  phase,
  transitions,
}: {
  phase: string;
  transitions: Transition[];
}) {
  const activeIndex = PHASES.indexOf(phase);
  const visited = new Set(
    transitions.flatMap((transition) =>
      [transition.from, transition.to].filter(
        (value): value is string => typeof value === "string",
      ),
    ),
  );
  const isEscalated = phase === "ESCALATED";

  return (
    <section className="incident-progress" aria-label="Incident progress">
      <div className="progress-heading">
        <div>
          <span className="eyebrow">WORKFLOW / STATE MACHINE</span>
          <h2>Incident progress</h2>
        </div>
        <span className={`progress-current${isEscalated ? " is-escalated" : ""}`}>
          {isEscalated ? "HUMAN HANDOFF" : `NOW / ${label(phase)}`}
        </span>
      </div>
      <ol className="phase-track">
        {PHASES.map((step, index) => {
          const current = !isEscalated && phase === step;
          const complete = isEscalated
            ? visited.has(step)
            : activeIndex > index && visited.has(step);
          const state = current ? "current" : complete ? "complete" : "pending";
          return (
            <li
              className={`phase-step phase-step-${state}`}
              key={step}
              aria-current={current ? "step" : undefined}
            >
              <span className="phase-node" aria-hidden="true">
                {complete ? "✓" : current ? "●" : ""}
              </span>
              <span className="phase-label">{label(step)}</span>
            </li>
          );
        })}
      </ol>
      <div className={`escalation-track${isEscalated ? " is-escalated" : ""}`}>
        <span className="escalation-branch" aria-hidden="true" />
        <span className="escalation-node" aria-hidden="true">
          {isEscalated ? "!" : ""}
        </span>
        <span>ESCALATED</span>
        <small>{isEscalated ? "Human handoff" : "Terminal handoff if blocked"}</small>
      </div>
    </section>
  );
}
