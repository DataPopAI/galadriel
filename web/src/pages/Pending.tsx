/** A page whose data source ships with the decision engine (Phase 10) or the Memory Desk (Phase 12). */
export function Pending({ title, what }: { title: string; what: string }): React.JSX.Element {
  return (
    <div className="card padded">
      <h2>{title}</h2>
      <p>
        Shows {what}. Its data comes from the decision engine, which is the next build phase; until then this page has
        nothing real to show, and it shows nothing rather than a simulation.
      </p>
    </div>
  );
}
