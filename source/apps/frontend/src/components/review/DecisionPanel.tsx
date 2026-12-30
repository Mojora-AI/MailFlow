/**
 * Why this document is where it is.
 *
 * The panel answers four questions in the order a reviewer asks them: what is
 * the verdict, what is holding it back, what is merely worth knowing, and what
 * exactly was checked. The last one is the gate checklist including the gates
 * that *passed* - a list that shows only failures leaves a reviewer unable to
 * tell "checked and fine" from "not checked at all".
 *
 * Everything rendered here comes from the decision row. The panel derives no
 * verdict of its own, because the browser is not the authority on any of it.
 */

import type { DecisionDetail, RuleSummary } from '@/api/types'
import { IconAlert, IconCheck, IconX } from '@/components/icons'
import { formatDateTime } from '@/lib/format'
import { automationModeLabel, decisionStateLabel, gateLabel } from '@/lib/labels'

export function DecisionPanel({
  decision,
  rule,
}: {
  decision: DecisionDetail | null
  /** Resolved separately; `null` when the rule is gone or unreadable here. */
  rule: RuleSummary | null
}): JSX.Element {
  if (decision === null) {
    return (
      <p className="muted" data-testid="decision-missing">
        Für dieses Dokument liegt noch keine automatische Bewertung vor. Es wurde
        weder freigegeben noch blockiert.
      </p>
    )
  }

  const blocking = decision.blocking_reasons
  const releasable =
    blocking.length === 0
    && !decision.locked
    && (decision.state === 'ready_for_quick_approval' || decision.state === 'auto_archivable')

  return (
    <div className="decision-panel" data-testid="decision-panel">
      <dl className="definition-list">
        <dt>Entscheidungsstatus</dt>
        <dd>
          <span
            className={`badge ${releasable ? 'badge-gold' : blocking.length ? 'badge-danger' : 'badge-warn'}`}
            data-status={decision.state}
            data-testid="decision-state"
          >
            {decisionStateLabel(decision.state)}
          </span>
        </dd>

        <dt>Automatisierungsmodus</dt>
        <dd>{automationModeLabel(decision.evaluated_mode)}</dd>

        <dt>Angewendete Regel</dt>
        <dd data-testid="decision-rule">
          {decision.applied_rule_id ? (
            <>
              {rule?.name ?? 'Regel angewendet'}
              <span className="small faint mono" style={{ marginLeft: '0.5rem' }}>
                Version {decision.applied_rule_version ?? '—'}
              </span>
            </>
          ) : (
            <span className="faint">Keine Regel angewendet</span>
          )}
        </dd>

        <dt>Bearbeitungsstand</dt>
        <dd className="mono small" data-testid="decision-lock-version">
          Version {decision.lock_version}
        </dd>

        <dt>Zuletzt bewertet</dt>
        <dd>{formatDateTime(decision.evaluated_at)}</dd>
      </dl>

      {decision.locked ? (
        <div className="alert alert-error" role="status" data-testid="decision-locked">
          <strong>Dieses Dokument ist gesperrt.</strong>
          {decision.lock_reason ? <div className="small">{decision.lock_reason}</div> : null}
        </div>
      ) : null}

      {blocking.length > 0 ? (
        <div className="alert alert-warn" role="status" data-testid="blocking-reasons">
          <strong>
            Freigabe derzeit nicht möglich - {blocking.length} Punkt
            {blocking.length === 1 ? '' : 'e'} zu klären:
          </strong>
          <ul className="reason-list">
            {blocking.map((reason, index) => (
              <li key={index}>
                <IconAlert size={13} />
                <span>{reason}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : (
        <div className="alert alert-ok" role="status" data-testid="no-blocking-reasons">
          <strong>Keine Blockade.</strong>{' '}
          {releasable
            ? 'Das Dokument kann freigegeben werden. Alle Prüfungen laufen unmittelbar vor der Ablage erneut.'
            : 'Es steht dennoch nicht zur Freigabe bereit - siehe Zustand und Prüfliste.'}
        </div>
      )}

      {decision.warnings.length > 0 ? (
        <div className="stack" data-testid="decision-warnings">
          <h3 className="small caps">Hinweise - nicht blockierend</h3>
          <ul className="issue-list">
            {decision.warnings.map((warning, index) => (
              <li key={index}>
                <IconAlert size={13} />
                <span>{warning}</span>
              </li>
            ))}
          </ul>
        </div>
      ) : null}

      {decision.reasons.length > 0 ? (
        <details className="reasoning" data-testid="decision-reasons">
          <summary>Begründung der Entscheidung</summary>
          <ul className="reason-list">
            {decision.reasons.map((reason, index) => (
              <li key={index}>
                <span>{reason}</span>
              </li>
            ))}
          </ul>
        </details>
      ) : null}

      {decision.gates.length > 0 ? (
        <details className="reasoning" data-testid="decision-gates">
          <summary>Prüfliste ({decision.gates.length})</summary>
          <div className="table-wrap">
            <table className="field-table">
              <thead>
                <tr>
                  <th scope="col">Prüfung</th>
                  <th scope="col">Ergebnis</th>
                  <th scope="col">Detail</th>
                </tr>
              </thead>
              <tbody>
                {decision.gates.map((gate, index) => (
                  <tr key={`${gate.gate}-${index}`} data-testid={`gate-${gate.gate}`}>
                    <th scope="row">{gateLabel(gate.gate)}</th>
                    <td>
                      {/* Word plus glyph: the result never rides on colour. */}
                      <span
                        className={`badge ${
                          gate.passed ? 'badge-ok' : gate.blocking ? 'badge-danger' : 'badge-warn'
                        }`}
                        data-status={gate.passed ? 'passed' : gate.blocking ? 'blocked' : 'warn'}
                      >
                        {gate.passed ? <IconCheck size={12} /> : <IconX size={12} />}
                        {gate.passed
                          ? 'Bestanden'
                          : gate.blocking
                            ? 'Blockiert'
                            : 'Hinweis'}
                      </span>
                    </td>
                    <td className="small">{gate.detail}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </details>
      ) : null}
    </div>
  )
}
