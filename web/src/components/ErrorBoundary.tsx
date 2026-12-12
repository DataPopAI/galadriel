import { Component, type ReactNode } from "react";

/**
 * One section's rendering fault never blanks the whole app (owner 2026-12-12: every section must keep working):
 * the top bar — START / STOP / REFRESH — and the other pages stay usable, and the fault is shown where it happened.
 */
export class ErrorBoundary extends Component<
  { name: string; children: ReactNode },
  { error: string | null }
> {
  override state = { error: null as string | null };

  static getDerivedStateFromError(e: unknown): { error: string } {
    return { error: e instanceof Error ? e.message : String(e) };
  }

  override render(): ReactNode {
    if (this.state.error !== null) {
      return (
        <div className="card padded neg" role="alert">
          {this.props.name} could not be drawn: {this.state.error}.{" "}
          <button
            type="button"
            onClick={() => {
              this.setState({ error: null });
            }}
          >
            Retry
          </button>
        </div>
      );
    }
    return this.props.children;
  }
}
