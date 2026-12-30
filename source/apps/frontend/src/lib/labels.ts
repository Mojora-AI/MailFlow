/**
 * German labels for the user interface.
 *
 * The backend answers in English - it is the machine-facing contract and stays
 * exactly as it is. Translation happens here, at the edge, so the surface the
 * user reads is consistently German while the API, the audit trail and the logs
 * keep their stable English identifiers.
 *
 * Every lookup falls back to the original string. An unmapped backend message is
 * then shown verbatim rather than swallowed - visibly untranslated beats
 * silently missing.
 */

/* ---------------------------------------------------------------- states -- */

const CONNECTION_STATUS: Record<string, string> = {
  not_connected: 'Nicht verbunden',
  pending_consent: 'Zustimmung ausstehend',
  connected: 'Verbunden',
  degraded: 'Eingeschränkt',
  reauthorization_required: 'Erneute Anmeldung erforderlich',
  revoked: 'Getrennt',
  error: 'Fehler',
}

const MAILBOX_STATUS: Record<string, string> = {
  pending: 'Ausstehend',
  active: 'Aktiv',
  disabled: 'Deaktiviert',
  error: 'Fehler',
}

const SYNC_STATUS: Record<string, string> = {
  running: 'Läuft',
  succeeded: 'Erfolgreich',
  partial: 'Teilweise',
  failed: 'Fehlgeschlagen',
}

const IMPORT_STATUS: Record<string, string> = {
  imported: 'Importiert',
  updated: 'Aktualisiert',
  removed_at_source: 'Quellseitig entfernt',
}

const STORAGE_STATUS: Record<string, string> = {
  metadata_only: 'Nur Metadaten',
  quarantined: 'In Quarantäne',
  blocked: 'Dateityp blockiert',
  too_large: 'Zu groß',
  failed: 'Fehlgeschlagen',
}

const GENERIC_STATUS: Record<string, string> = {
  ok: 'In Ordnung',
  active: 'Aktiv',
  inactive: 'Inaktiv',
  archived: 'Archiviert',
  on_hold: 'Pausiert',
  completed: 'Abgeschlossen',
  invited: 'Eingeladen',
  disabled: 'Deaktiviert',
  success: 'Erfolgreich',
  failure: 'Fehlgeschlagen',
  denied: 'Abgelehnt',
  user: 'Benutzer',
  shared: 'Freigegeben',
  unknown: 'Unbekannt',
}

/**
 * The document workflow state, as shown to a reviewer.
 *
 * Deliberately not the raw enum wording: "needs_review" is a machine state,
 * "Prüfung erforderlich" is what a person acts on.
 */
const PROCESSING_STATUS: Record<string, string> = {
  discovered: 'Anhang erkannt',
  stored: 'Gespeichert',
  analysed: 'Analysiert',
  needs_review: 'Prüfung erforderlich',
  ready_to_archive: 'Bereit zur Archivierung',
  archived: 'Archiviert',
  unsupported: 'Nicht auswertbar',
  failed: 'Fehlgeschlagen',
}

const DOCUMENT_TYPES: Record<string, string> = {
  invoice: 'Rechnung',
  credit_note: 'Gutschrift',
  quote: 'Angebot',
  order: 'Bestellung',
  delivery_note: 'Lieferschein',
  reminder: 'Mahnung',
  other: 'Sonstiges Dokument',
  unknown: 'Unklar – manuelle Prüfung',
}

/**
 * The four review states. `proposed` is worded as a suggestion on purpose: it
 * must never read like a result the system arrived at.
 */
const REVIEW_STATUS: Record<string, string> = {
  proposed: 'Vorgeschlagen',
  confirmed: 'Bestätigt',
  corrected: 'Korrigiert',
  rejected: 'Abgelehnt',
}

const ARCHIVE_PREVIEWED = 'Vorschau erzeugt'

const ARCHIVE_STATUS: Record<string, string> = {
  previewed: ARCHIVE_PREVIEWED,
  archived: 'Archiviert',
  failed: 'Archivierung fehlgeschlagen',
}

const EXTRACTION_STATUS: Record<string, string> = {
  not_attempted: 'Nicht ausgewertet',
  succeeded: 'Text ausgelesen',
  partial: 'Teilweise ausgelesen',
  ocr_unavailable: 'Keine Texterkennung verfügbar',
  unsupported: 'Format nicht auswertbar',
  failed: 'Auswertung fehlgeschlagen',
}

const CLASSIFICATION_METHODS: Record<string, string> = {
  structured_xml: 'Maschinenlesbare E-Rechnung',
  text_heuristics: 'Textmerkmale',
  format_only: 'Nur Dateiformat',
  manual: 'Manuell festgelegt',
}

const FIELD_SOURCES: Record<string, string> = {
  structured_xml: 'E-Rechnungs-Datenfeld',
  document_text: 'Dokumenttext',
  filename: 'Dateiname',
  mail_subject: 'E-Mail-Betreff',
  mail_body: 'E-Mail-Text',
  manual: 'Manuell eingetragen',
}

/**
 * The generic lookup used by `StatusBadge` when no specific function applies.
 *
 * `EXTRACTION_STATUS` and `ARCHIVE_STATUS` are deliberately **not** merged in:
 * they reuse the keys `succeeded`, `partial` and `failed` with a narrower
 * meaning, and merging them would silently relabel a synchronisation run as
 * "Text ausgelesen". Those two vocabularies are reachable only through their own
 * functions, where the context is unambiguous.
 */
const STATUS_LABELS: Record<string, string> = {
  ...GENERIC_STATUS,
  ...MAILBOX_STATUS,
  ...SYNC_STATUS,
  ...IMPORT_STATUS,
  ...STORAGE_STATUS,
  ...REVIEW_STATUS,
  ...PROCESSING_STATUS,
  ...CONNECTION_STATUS,
  // Only the archive state that does not collide with an existing key.
  previewed: ARCHIVE_PREVIEWED,
}

export function processingStatusLabel(status: string): string {
  return PROCESSING_STATUS[status] ?? statusLabel(status)
}

export function documentTypeLabel(type: string): string {
  return DOCUMENT_TYPES[type] ?? statusLabel(type)
}

export function reviewStatusLabel(status: string): string {
  return REVIEW_STATUS[status] ?? statusLabel(status)
}

export function archiveStatusLabel(status: string): string {
  return ARCHIVE_STATUS[status] ?? statusLabel(status)
}

export function extractionStatusLabel(status: string): string {
  return EXTRACTION_STATUS[status] ?? statusLabel(status)
}

export function classificationMethodLabel(method: string): string {
  return CLASSIFICATION_METHODS[method] ?? statusLabel(method)
}

export function fieldSourceLabel(source: string): string {
  return FIELD_SOURCES[source] ?? statusLabel(source)
}

/* ------------------------------------------------------- invoice fields -- */

const INVOICE_FIELD_LABELS: Record<string, string> = {
  invoice_number: 'Rechnungsnummer',
  invoice_date: 'Rechnungsdatum',
  service_date: 'Leistungsdatum',
  due_date: 'Fälligkeitsdatum',
  issuer_name: 'Aussteller',
  issuer_address: 'Adresse des Ausstellers',
  issuer_vat_id: 'UID des Ausstellers',
  recipient_name: 'Empfänger',
  recipient_address: 'Adresse des Empfängers',
  recipient_vat_id: 'UID des Empfängers',
  iban: 'IBAN',
  currency: 'Währung',
  net_amount: 'Nettobetrag',
  tax_amount: 'Steuerbetrag',
  gross_amount: 'Bruttobetrag',
  order_number: 'Bestellnummer',
  project_reference: 'Projektreferenz',
  customer_number: 'Kundennummer',
  payment_reference: 'Zahlungsreferenz',
  notes: 'Hinweise',
}

export function invoiceFieldLabel(key: string): string {
  return INVOICE_FIELD_LABELS[key] ?? key.replace(/_/g, ' ')
}

/**
 * Confidence as a word rather than a number.
 *
 * The bands mirror the backend thresholds. A "klar" reading still requires a
 * human decision - it only says the proposal is worth a quick look rather than
 * a careful one.
 */
export function confidenceBand(value: number): 'high' | 'medium' | 'low' {
  if (value >= 0.8) return 'high'
  if (value >= 0.55) return 'medium'
  return 'low'
}

export function confidenceLabel(value: number): string {
  return { high: 'Klarer Vorschlag', medium: 'Vorschlag mit Vorbehalt', low: 'Unsicher' }[
    confidenceBand(value)
  ]
}

export function formatConfidence(value: number): string {
  return `${Math.round(value * 100)} %`
}

/**
 * Money for display.
 *
 * The backend sends a decimal *string* precisely so the value does not pass
 * through a binary float. Parsing it here would undo that, so the string is
 * formatted by splitting it - the digits that arrive are the digits shown.
 */
export function formatMoney(
  amount: string | null | undefined,
  currency?: string | null,
): string {
  if (amount === null || amount === undefined || amount === '') return '—'
  const negative = amount.startsWith('-')
  const [whole = '0', fraction = '00'] = amount.replace('-', '').split('.')
  const grouped = whole.replace(/\B(?=(\d{3})+(?!\d))/g, '.')
  const rendered = `${negative ? '−' : ''}${grouped},${fraction.padEnd(2, '0').slice(0, 2)}`
  return currency ? `${rendered} ${currency}` : rendered
}

export function statusLabel(status: string): string {
  return STATUS_LABELS[status] ?? status.replace(/_/g, ' ')
}

export function connectionStatusLabel(status: string): string {
  return CONNECTION_STATUS[status] ?? statusLabel(status)
}

export function storageStatusLabel(status: string): string {
  return STORAGE_STATUS[status] ?? statusLabel(status)
}

/* ----------------------------------------------------------------- roles -- */

const ROLES: Record<string, string> = {
  platform_admin: 'Plattform-Administration',
  tenant_admin: 'Administration',
  reviewer: 'Prüfung',
  member: 'Mitglied',
  auditor: 'Revision',
}

export function roleLabel(role: string | null | undefined): string {
  if (!role) return 'Ohne Rolle'
  return ROLES[role] ?? role
}

/* --------------------------------------------------------------- metrics -- */

const METRIC_LABELS: Record<string, string> = {
  mailboxes: 'Postfächer',
  mailboxes_enabled: 'Aktive Postfächer',
  customers: 'Kunden',
  projects: 'Projekte',
  messages_imported_today: 'E-Mails heute',
  messages_total: 'E-Mails gesamt',
  attachments_total: 'Anhänge',
  pending_reviews: 'Offene Prüfungen',
  documents_detected: 'Erkannte Dokumente',
  sync_errors: 'Importfehler',
  documents_ready_to_archive: 'Bereit zur Archivierung',
  documents_archived: 'Archivierte Dokumente',
}

export function metricLabel(key: string): string {
  return METRIC_LABELS[key] ?? key
}

/* ------------------------------------------------- backend message strings -- */

/**
 * Exact backend sentences, mapped to German.
 *
 * Keyed on the full string because these are stable, deliberately-worded
 * messages defined in one place per subject on the server. If one changes, the
 * fallback shows the English original - which is a visible prompt to add the new
 * key, not a silent regression.
 */
const MESSAGES: Record<string, string> = {
  // --- Microsoft connection status ---------------------------------------
  'Microsoft 365 is not configured on this installation. No connection exists and no Microsoft data is being accessed.':
    'Microsoft 365 ist auf dieser Installation nicht konfiguriert. Es besteht keine Verbindung und es werden keine Microsoft-Daten abgerufen.',
  'Microsoft 365 is configured but not connected. A tenant administrator can start the connection. MailFlow will request read-only permissions.':
    'Microsoft 365 ist konfiguriert, aber nicht verbunden. Die Administration des Unternehmens kann die Verbindung herstellen. MailFlow fordert ausschließlich Leseberechtigungen an.',
  'The Microsoft consent has been started but not completed yet.':
    'Die Microsoft-Zustimmung wurde begonnen, aber noch nicht abgeschlossen.',
  'Microsoft 365 is connected with read-only permissions.':
    'Microsoft 365 ist mit ausschließlich lesenden Berechtigungen verbunden.',
  'Microsoft 365 is connected but the last call failed. It will be retried.':
    'Microsoft 365 ist verbunden, der letzte Aufruf ist jedoch fehlgeschlagen. Er wird wiederholt.',
  'Microsoft 365 must be authorised again. The stored authorisation is no longer valid.':
    'Microsoft 365 muss erneut autorisiert werden. Die gespeicherte Autorisierung ist nicht mehr gültig.',
  'The Microsoft 365 connection was disconnected.':
    'Die Microsoft-365-Verbindung wurde getrennt.',
  'The Microsoft 365 connection reported an error.':
    'Die Microsoft-365-Verbindung meldet einen Fehler.',

  // --- dashboard ----------------------------------------------------------
  'Mail is imported read-only. MailFlow never sends, replies, moves or deletes anything in Microsoft 365. Classification and archiving are not part of this phase.':
    'E-Mails werden ausschließlich lesend importiert. MailFlow sendet, beantwortet, verschiebt und löscht nichts in Microsoft 365. Klassifizierung und Archivierung sind nicht Teil dieser Phase.',
  'Microsoft 365 is not connected yet.': 'Microsoft 365 ist noch nicht verbunden.',
  'No mailbox has been enabled for import yet.':
    'Es wurde noch kein Postfach für den Import aktiviert.',
  'Document analysis is not part of this phase.':
    'Die Dokumentanalyse ist nicht Teil dieser Phase.',

  // --- synchronisation failures ------------------------------------------
  'Microsoft 365 is temporarily unavailable or throttling requests.':
    'Microsoft 365 ist vorübergehend nicht erreichbar oder drosselt Anfragen.',
  'The Microsoft access token expired and had to be renewed.':
    'Das Microsoft-Zugriffstoken war abgelaufen und wurde erneuert.',
  'Microsoft 365 refused the request. The connection may need to be re-authorised, or the required read permission was not granted.':
    'Microsoft 365 hat die Anfrage abgelehnt. Möglicherweise muss die Verbindung erneut autorisiert werden, oder die erforderliche Leseberechtigung wurde nicht erteilt.',
  'The mailbox or folder no longer exists in Microsoft 365.':
    'Das Postfach oder der Ordner existiert in Microsoft 365 nicht mehr.',
  'The incremental synchronisation token expired. A bounded full import will run instead.':
    'Das Token für die inkrementelle Synchronisierung ist abgelaufen. Stattdessen läuft ein begrenzter Vollimport.',
  'Microsoft 365 reported an error that will not resolve by retrying.':
    'Microsoft 365 meldet einen Fehler, der sich durch Wiederholen nicht beheben lässt.',
  'Microsoft 365 could not be reached.': 'Microsoft 365 war nicht erreichbar.',
}

export function backendMessage(message: string | null | undefined): string {
  if (!message) return ''
  return MESSAGES[message] ?? message
}

/* ------------------------------------------------------------ API errors -- */

/**
 * Error codes are the stable part of the error envelope, so the mapping is keyed
 * on the code rather than on the message text.
 */
const ERROR_MESSAGES: Record<string, string> = {
  unauthenticated: 'Bitte melden Sie sich an.',
  invalid_credentials: 'E-Mail-Adresse oder Passwort ist falsch.',
  session_expired: 'Die Sitzung ist abgelaufen. Bitte melden Sie sich erneut an.',
  forbidden: 'Diese Aktion ist mit Ihrer Rolle nicht möglich.',
  not_found: 'Der Datensatz existiert nicht.',
  conflict: 'Die Anfrage steht im Konflikt mit dem aktuellen Stand.',
  tenant_context_required: 'Es ist kein Unternehmen ausgewählt.',
  tenant_context_stale: 'Das aktive Unternehmen hat sich geändert. Bitte neu laden.',
  integration_not_configured: 'Microsoft 365 ist auf dieser Installation nicht konfiguriert.',
  integration_error: 'Microsoft 365 hat einen Fehler gemeldet.',
  validation_failed: 'Die Eingaben sind unvollständig oder ungültig.',
  rate_limited: 'Zu viele Versuche. Bitte warten Sie einen Moment.',
  service_unavailable: 'Ein benötigter Dienst ist derzeit nicht erreichbar.',
  internal_error: 'Ein unerwarteter Fehler ist aufgetreten.',
  method_not_allowed: 'Diese Aktion ist an dieser Stelle nicht möglich.',
  connection_required: 'Verbinden Sie zuerst Microsoft 365.',
  connection_unusable: 'Die Microsoft-365-Verbindung ist nicht nutzbar. Bitte neu verbinden.',
  sync_already_running: 'Für dieses Postfach läuft bereits ein Import.',
  mailbox_disabled: 'Die Verarbeitung ist für dieses Postfach deaktiviert.',
  unacceptable_scopes: 'Die erteilten Microsoft-Berechtigungen sind nicht akzeptabel.',
  consent_aborted: 'Die Microsoft-Zustimmung wurde nicht abgeschlossen.',
  state_expired: 'Die Verbindungsanfrage ist abgelaufen. Bitte erneut starten.',
  state_replayed: 'Die Verbindungsanfrage wurde bereits verwendet.',
  unknown_state: 'Die Verbindungsanfrage ist ungültig.',
  attachment_not_stored: 'Für diesen Anhang ist kein Inhalt gespeichert.',

  // --- automation (Phase 4) ----------------------------------------------
  automatic_mode_requires_confirmation:
    'Der automatische Modus muss ausdrücklich bestätigt werden.',
  job_not_retryable: 'Nur dauerhaft fehlgeschlagene Jobs können erneut eingeplant werden.',
  no_active_mailbox: 'Es ist kein aktives Postfach für die Verarbeitung eingerichtet.',

  // --- document workflow (Phase 3) ---------------------------------------
  too_large: 'Der Anhang überschreitet die zulässige Größe und wurde nicht gespeichert.',
  attachment_gone: 'Der Anhang ist in Microsoft 365 nicht mehr vorhanden.',
  blocked_extension: 'Dieser Dateityp wird nicht gespeichert.',
  download_failed:
    'Der Anhang konnte nicht von Microsoft 365 geladen werden. Der Abruf kann erneut '
    + 'gestartet werden.',
  attachment_fetch_failed: 'Der Anhang konnte nicht abgerufen werden.',
  graph_unavailable: 'Die Anhangsliste konnte nicht von Microsoft 365 geladen werden.',
  no_invoice_data: 'Für dieses Dokument liegen keine Rechnungsdaten vor.',
  no_assignment: 'Für dieses Dokument liegt kein Zuordnungsvorschlag vor.',
  document_rejected: 'Das Dokument wurde abgelehnt und kann nicht mehr geändert werden.',
  already_archived: 'Das Dokument ist bereits archiviert.',
  project_customer_mismatch: 'Das gewählte Projekt gehört zu einem anderen Kunden.',
  archive_not_releasable: 'Die Voraussetzungen für die Archivierung sind nicht erfüllt.',
  archive_target_changed:
    'Das Archivziel hat sich geändert. Bitte die Vorschau erneut prüfen.',
  original_missing: 'Die Originaldatei ist nicht mehr verfügbar.',
  key_exists: 'An dieser Stelle liegt bereits eine Datei.',
  path_escape: 'Der Archivpfad ist ungültig.',
  key_too_long: 'Der Archivpfad ist zu lang.',

  // --- review and release (Phase 4 part 3) --------------------------------
  // These are the codes the review workspace switches on. Each one is a state
  // the reviewer can do something about, so each gets a sentence that says what.
  decision_out_of_date:
    'Das Dokument wurde zwischenzeitlich geändert. Der aktuelle Stand wurde neu '
    + 'geladen. Bitte prüfen Sie Ihre Eingaben und speichern Sie die Änderung erneut.',
  document_archived:
    'Das Dokument ist bereits archiviert und kann nicht mehr geändert werden.',
  approval_blocked: 'Dieses Dokument erfüllt die Voraussetzungen für eine Freigabe nicht.',
  not_approvable: 'Das Dokument steht derzeit nicht zur Freigabe bereit.',
  tenant_mode_requires_manual_release:
    'Der Automatisierungsmodus dieses Unternehmens verlangt eine manuelle Ablage.',
  idempotency_key_invalid: 'Der Freigabeschlüssel fehlt oder hat ein unzulässiges Format.',
  idempotency_key_reused:
    'Dieser Freigabeschlüssel wurde bereits für eine andere Anfrage verwendet.',
  too_many_collisions: 'Im Archiv liegen zu viele gleichnamige Dateien.',
  missing: 'Das archivierte Dokument ist nicht mehr vorhanden.',
  // Deliberately says what to do and nothing about the other document: which
  // record holds that place is not this reviewer's business, and a key or a
  // hash in the browser would be storage detail leaking into the product.
  archive_object_claimed:
    'Am vorgesehenen Archivort ist bereits eine andere Ablage verzeichnet. '
    + 'Die Freigabe wurde nicht ausgeführt. Bitte erneut prüfen.',
}

/* ------------------------------------------------- automation decision ---- */

/**
 * The decision states, in the reviewer's words.
 *
 * Deliberately sentences about *this document*, not category names: "Bereit zur
 * Freigabe" tells a reviewer what to do next, `ready_for_quick_approval` does
 * not.
 */
const DECISION_STATES: Record<string, string> = {
  pending_processing: 'Noch nicht verarbeitet',
  processing: 'Wird verarbeitet',
  ready_for_review: 'Prüfung erforderlich',
  ready_for_quick_approval: 'Bereit zur Freigabe',
  auto_archivable: 'Bereit zur Freigabe',
  archiving: 'Wird archiviert',
  archived: 'Archiviert',
  blocked: 'Blockiert',
  failed: 'Fehlgeschlagen',
}

export function decisionStateLabel(state: string | null | undefined): string {
  if (!state) return 'Nicht bewertet'
  return DECISION_STATES[state] ?? statusLabel(state)
}

/** The per-document outcome of a release, in the reviewer's words. */
const APPROVAL_STATUS: Record<string, string> = {
  eligible: 'Freigabefähig',
  archived: 'Archiviert',
  already_archived: 'Bereits archiviert',
  blocked: 'Blockiert',
  stale: 'Veraltet',
  failed: 'Fehlgeschlagen',
  not_found: 'Nicht verfügbar',
}

export function approvalStatusLabel(status: string): string {
  return APPROVAL_STATUS[status] ?? statusLabel(status)
}

/**
 * The gate names the backend records, as a person reads them.
 *
 * A gate whose name is not in this table still renders - the backend's German
 * `detail` sentence is what the reviewer acts on, and the name is the heading.
 */
/**
 * Every gate `decisions.evaluate` can record, as a person reads it.
 *
 * The names are identifiers, and the fallback used to turn an unmapped one into
 * `no_rule_conflict` → "no rule conflict": English, underscore-derived, in a
 * German interface. The table therefore covers the gates the backend actually
 * mints rather than a guess at them; a frontend test pins the two lists
 * together so a new gate cannot quietly arrive unnamed.
 */
const GATES: Record<string, string> = {
  amounts_complete: 'Beträge vollständig',
  amounts_consistent: 'Betragsprüfung',
  attachment_stored: 'Anhang gespeichert',
  attribution_strong: 'Belastbarkeit der Zuordnung',
  confidence: 'Sicherheit der Erkennung',
  content_hash: 'Prüfsumme des Anhangs',
  currency: 'Währung',
  customer_assigned: 'Kundenzuordnung',
  document_type_supported: 'Dokumenttyp',
  due_after_invoice: 'Fälligkeitsdatum',
  extraction: 'Texterkennung',
  gross_amount: 'Bruttobetrag',
  hash_not_archived: 'Inhalt noch nicht archiviert',
  invoice_date: 'Rechnungsdatum',
  invoice_date_plausible: 'Plausibilität des Rechnungsdatums',
  invoice_number: 'Rechnungsnummer',
  issuer_identified: 'Lieferant erkannt',
  mode_permits_automatic: 'Automatisierungsmodus',
  no_assignment_conflict: 'Eindeutigkeit der Zuordnung',
  no_manual_review_flag: 'Manuelle Prüfung angefordert',
  no_processing_error: 'Verarbeitung ohne Fehler',
  no_rule_conflict: 'Regelkonflikt',
  no_validation_issues: 'Validierungshinweise',
  not_a_duplicate: 'Dublettenprüfung',
  project_assigned: 'Projektzuordnung',
  rule_forces_review: 'Regel verlangt Prüfung',
  sign_matches_type: 'Vorzeichen des Betrags',
  type_matches_claim: 'Dateityp gegen Angabe',
}

/**
 * A gate whose name is not in the table gets a neutral German heading rather
 * than its identifier. Nothing is lost: every gate carries a German detail
 * sentence beside it, which is what the reviewer acts on.
 */
export function gateLabel(name: string): string {
  return GATES[name] ?? 'Weitere Prüfung'
}

/** The gate names this build knows how to name. Used by the contract test. */
export const KNOWN_GATES: readonly string[] = Object.keys(GATES)

/**
 * `fallback` is the message the backend sent. It is shown untranslated rather
 * than swallowed when a code is not in the table yet, so a new backend error
 * still reaches the user. Callers that name a known code may omit it.
 */
export function errorMessage(code: string, fallback = ''): string {
  return ERROR_MESSAGES[code] ?? backendMessage(fallback)
}

/* -------------------------------------------------------------- OAuth scopes */

/**
 * Purposes keyed on the scope name rather than on the backend's English
 * sentence, because the scope name is the identifier a customer's administrator
 * actually recognises from the Microsoft consent dialog.
 */
const SCOPE_PURPOSES: Record<string, string> = {
  openid: 'Anmeldung der zustimmenden Administration.',
  profile: 'Anzeigename des zustimmenden Kontos lesen.',
  offline_access:
    'Aktualisierungstoken erhalten, damit der Import ohne erneute Anmeldung weiterläuft.',
  'User.Read': 'Verbundenes Konto und dessen Microsoft-Organisation identifizieren.',
  'Mail.Read':
    'Metadaten und Inhalt des ausgewählten Postfachs lesen. Ausschließlich lesend.',
}

export function scopePurpose(scope: string, fallback: string): string {
  return SCOPE_PURPOSES[scope] ?? backendMessage(fallback)
}

/* ------------------------------------------------------------- formatting -- */

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`
  return `${(size / (1024 * 1024)).toFixed(1)} MB`
}

export function formatNumber(value: number): string {
  return value.toLocaleString('de-DE')
}

/* ------------------------------------------------- automation (P4/2) -- */

const AUTOMATION_MODES: Record<string, string> = {
  safe: 'Sicher',
  assisted: 'Assistiert',
  automatic: 'Automatisch',
}

/** One sentence per mode, so the choice is made on what it does. */
const AUTOMATION_MODE_DESCRIPTIONS: Record<string, string> = {
  safe:
    'E-Mails und Anhänge werden automatisch abgerufen und ausgewertet. Jede fachliche '
    + 'Entscheidung bleibt vollständig manuell.',
  assisted:
    'Alles wird automatisch vorbereitet. Ein eindeutiger Fall braucht nur noch eine '
    + 'Gesamtfreigabe; unklare Fälle gehen weiterhin in die Prüfung.',
  automatic:
    'Vollständig geprüfte Dokumente werden ohne Rückfrage lokal archiviert. Unsichere '
    + 'Fälle niemals.',
}

const JOB_TYPES: Record<string, string> = {
  mailbox_sync: 'Postfach synchronisieren',
  attachment_discovery: 'Anhänge entdecken',
  document_processing: 'Dokument verarbeiten',
  auto_archive: 'Automatisch archivieren',
  backfill: 'Nachverarbeitung',
}

const JOB_STATUS: Record<string, string> = {
  pending: 'Wartet',
  leased: 'Wird ausgeführt',
  succeeded: 'Erfolgreich',
  failed: 'Fehlgeschlagen – Wiederholung geplant',
  dead: 'Dauerhaft fehlgeschlagen',
  cancelled: 'Abgebrochen',
}

export function automationModeLabel(mode: string): string {
  return AUTOMATION_MODES[mode] ?? statusLabel(mode)
}

export function automationModeDescription(mode: string): string {
  return AUTOMATION_MODE_DESCRIPTIONS[mode] ?? ''
}

export function jobTypeLabel(type: string): string {
  return JOB_TYPES[type] ?? statusLabel(type)
}

export function jobStatusLabel(status: string): string {
  return JOB_STATUS[status] ?? statusLabel(status)
}
