/** Contracts mirrored from the backend OpenAPI document. */

export type Role = 'platform_admin' | 'tenant_admin' | 'reviewer' | 'member' | 'auditor'

export type Permission =
  | 'tenant:read'
  | 'tenant:manage'
  | 'settings:read'
  | 'settings:manage'
  | 'membership:read'
  | 'membership:manage'
  | 'customer:read'
  | 'customer:manage'
  | 'project:read'
  | 'project:manage'
  | 'audit:read'
  | 'integration:read'
  | 'integration:manage'
  | 'mailbox:read'
  | 'mailbox:manage'
  | 'message:read'
  | 'attachment:read'
  | 'attachment:download'
  | 'sync:read'
  | 'sync:trigger'
  | 'document:read'
  | 'document:process'
  | 'document:review'
  | 'document:archive'
  | 'automation:read'
  | 'automation:manage'
  | 'rule:read'
  | 'rule:manage'

export interface ApiErrorBody {
  error: {
    code: string
    message: string
    correlation_id: string | null
    details?: Array<{ location?: string; message?: string; type?: string }>
  }
}

export interface TenantOption {
  tenant_id: string
  slug: string
  name: string
  role: Role
  status: string
  via_platform_elevation: boolean
}

export interface TokenResponse {
  access_token: string
  token_type: string
  expires_in: number
  active_tenant_id: string | null
  requires_tenant_selection: boolean
}

export interface LoginResponse extends TokenResponse {
  tenants: TenantOption[]
}

export interface ActiveTenantSummary {
  tenant_id: string
  slug: string
  name: string
  role: Role
  via_platform_elevation: boolean
  permissions: Permission[]
}

export interface CurrentUser {
  id: string
  email: string
  display_name: string
  is_platform_admin: boolean
  last_login_at: string | null
  active_tenant: ActiveTenantSummary | null
  tenants: TenantOption[]
}

export interface Page<T> {
  items: T[]
  total: number
  page: number
  page_size: number
}

export interface Customer {
  id: string
  tenant_id: string
  name: string
  customer_number: string | null
  known_email_domains: string[]
  status: 'active' | 'inactive' | 'archived'
  notes: string | null
  created_at: string
  updated_at: string
}

export interface Project {
  id: string
  tenant_id: string
  customer_id: string | null
  name: string
  project_number: string | null
  description: string | null
  status: 'active' | 'on_hold' | 'completed' | 'archived'
  archive_path_hint: string | null
  created_at: string
  updated_at: string
}

export interface Membership {
  id: string
  tenant_id: string
  role: Role
  status: 'active' | 'invited' | 'disabled'
  created_at: string
  updated_at: string
  user: {
    id: string
    email: string
    display_name: string
    status: 'active' | 'invited' | 'disabled'
    last_login_at: string | null
    has_local_password: boolean
  }
}

export interface TenantSetting {
  id: string
  tenant_id: string
  key: string
  value: Record<string, unknown>
  description: string | null
  created_at: string
  updated_at: string
}

export interface Tenant {
  id: string
  name: string
  slug: string
  status: string
  default_locale: string
  default_timezone: string
  created_at: string
  updated_at: string
}

export interface AuditEvent {
  id: string
  tenant_id: string | null
  actor_type: 'user' | 'system' | 'integration'
  actor_user_id: string | null
  actor_label: string | null
  action: string
  resource_type: string | null
  resource_id: string | null
  outcome: 'success' | 'failure' | 'denied'
  correlation_id: string | null
  metadata: Record<string, unknown>
  source_ip_prefix: string | null
  created_at: string
}

export type ConnectionStatus =
  | 'not_connected'
  | 'pending_consent'
  | 'connected'
  | 'degraded'
  | 'reauthorization_required'
  | 'revoked'
  | 'error'

export interface RequiredScope {
  scope: string
  purpose: string
  write_access: boolean
}

export interface MicrosoftStatus {
  configured: boolean
  mode: string
  integration_activated: boolean
  status: ConnectionStatus
  connection_id: string | null
  connection_type: string | null
  microsoft_tenant_id: string | null
  microsoft_tenant_name: string | null
  microsoft_account: string | null
  granted_scopes: string[]
  connected_at: string | null
  connected_by_user_id: string | null
  last_validated_at: string | null
  expires_at: string | null
  revoked_at: string | null
  error_code: string | null
  available_actions: string[]
  required_scopes: RequiredScope[]
  read_only: boolean
  message: string
}

export interface StartConnectionResponse {
  authorization_url: string
  connection_id: string
  requested_scopes: string[]
  expires_in_seconds: number
}

export interface MicrosoftMailboxCandidate {
  microsoft_mailbox_id: string
  address: string
  display_name: string | null
  mailbox_type: string
  already_configured: boolean
}

export type MailboxStatus = 'pending' | 'active' | 'disabled' | 'error'

export interface Mailbox {
  id: string
  tenant_id: string
  microsoft_connection_id: string | null
  microsoft_mailbox_id: string | null
  address: string
  display_name: string | null
  mailbox_type: string
  status: MailboxStatus
  processing_enabled: boolean
  initial_sync_completed_at: string | null
  last_sync_started_at: string | null
  last_sync_completed_at: string | null
  last_successful_sync_at: string | null
  last_error_code: string | null
  created_at: string
  updated_at: string
}

export type SyncStatus = 'running' | 'succeeded' | 'partial' | 'failed'

export interface SyncRun {
  id: string
  tenant_id: string
  mailbox_id: string
  trigger_type: 'initial' | 'manual' | 'scheduled'
  status: SyncStatus
  started_at: string
  completed_at: string | null
  discovered_count: number
  created_count: number
  updated_count: number
  removed_count: number
  skipped_count: number
  error_count: number
  pages_fetched: number
  throttled_count: number
  correlation_id: string | null
  error_code: string | null
  safe_error_summary: string | null
}

export interface MailboxSyncStatus {
  mailbox_id: string
  address: string
  processing_enabled: boolean
  status: MailboxStatus
  initial_sync_completed: boolean
  last_successful_sync_at: string | null
  last_error_code: string | null
  running: boolean
  latest_run: SyncRun | null
}

export type AttachmentStorageStatus =
  | 'metadata_only'
  | 'quarantined'
  | 'blocked'
  | 'too_large'
  | 'failed'

export interface Attachment {
  id: string
  message_id: string
  /** The original name as it arrived, kept for traceability. */
  name: string
  /** Normalised name; the only one used for a download. */
  safe_name: string
  content_type: string | null
  size: number
  is_inline: boolean
  content_id: string | null
  attachment_type: string
  storage_status: AttachmentStorageStatus
  checksum_sha256: string | null
  downloaded_at: string | null
  storage_error_code: string | null
  downloadable: boolean
}

export type MessageImportStatus = 'imported' | 'updated' | 'removed_at_source'

export interface MessageListItem {
  id: string
  tenant_id: string
  mailbox_id: string
  subject: string | null
  sender_name: string | null
  sender_address: string | null
  received_at: string | null
  has_attachments: boolean
  attachment_count: number
  importance: string | null
  is_read: boolean
  import_status: MessageImportStatus
  imported_at: string
}

export interface MessageDetail {
  id: string
  tenant_id: string
  mailbox_id: string
  microsoft_message_id: string
  internet_message_id: string | null
  conversation_id: string | null
  subject: string | null
  sender_name: string | null
  sender_address: string | null
  to_recipients: string[]
  cc_recipients: string[]
  received_at: string | null
  sent_at: string | null
  importance: string | null
  is_read: boolean
  has_attachments: boolean
  web_link: string | null
  /** Sanitised on the server before storage; never a raw payload. */
  body_html: string | null
  body_text: string | null
  body_preview: string | null
  body_content_type: string | null
  body_sanitized: boolean
  body_truncated: boolean
  blocked_remote_content: number
  import_status: MessageImportStatus
  imported_at: string
  removed_at_source_at: string | null
  attachments: Attachment[]
}

export interface DashboardMetric {
  key: string
  value: number | null
  available: boolean
  reason: string | null
}

export interface DashboardSummary {
  tenant_name: string
  microsoft_status: string
  microsoft_configured: boolean
  integration_activated: boolean
  connected_mailboxes: number
  last_successful_sync_at: string | null
  metrics: DashboardMetric[]
  notice: string
  phase: string
}

/* ------------------------------------------------- document workflow (P3) -- */

export type AttachmentProcessingStatus =
  | 'discovered'
  | 'stored'
  | 'analysed'
  | 'needs_review'
  | 'ready_to_archive'
  | 'archived'
  | 'unsupported'
  | 'failed'

export type DocumentType =
  | 'invoice'
  | 'credit_note'
  | 'quote'
  | 'order'
  | 'delivery_note'
  | 'reminder'
  | 'other'
  | 'unknown'

export type ClassificationMethod =
  | 'structured_xml'
  | 'text_heuristics'
  | 'format_only'
  | 'manual'

export type ExtractionStatus =
  | 'not_attempted'
  | 'succeeded'
  | 'partial'
  | 'ocr_unavailable'
  | 'unsupported'
  | 'failed'

/**
 * The human decision state. `proposed` is the machine's opinion and never a
 * result - the whole workflow turns on that distinction.
 */
export type ReviewStatus = 'proposed' | 'confirmed' | 'corrected' | 'rejected'

export type ArchiveStatus = 'previewed' | 'archived' | 'failed'

export type FieldSource =
  | 'structured_xml'
  | 'document_text'
  | 'filename'
  | 'mail_subject'
  | 'mail_body'
  | 'manual'

export interface DocumentAttachment {
  id: string
  message_id: string
  name: string
  safe_name: string
  content_type: string | null
  /** What the bytes say the file is; `content_type` is only what was claimed. */
  detected_content_type: string | null
  size: number
  is_inline: boolean
  attachment_type: string
  storage_status: AttachmentStorageStatus
  processing_status: AttachmentProcessingStatus
  checksum_sha256: string | null
  type_verified: boolean
  type_mismatch: boolean
  duplicate_of_attachment_id: string | null
  fetch_attempts: number
  downloaded_at: string | null
  last_processed_at: string | null
  storage_error_code: string | null
  processing_error_code: string | null
  processing_error_message: string | null
  downloadable: boolean
  analysis_id: string | null
}

export interface ClassificationSignal {
  signal: string
  weight: number
  detail: string
}

export interface InvoiceField {
  field_key: string
  /** Exactly as it stood in the document. */
  raw_value: string | null
  normalized_value: string | null
  manual_value: string | null
  /** The value in force: a correction wins over the recognised value. */
  effective_value: string | null
  confidence: number
  source: FieldSource
  evidence: string | null
  corrected_at: string | null
}

export interface ValidationIssue {
  code: string
  field: string | null
  message: string
}

export interface InvoiceData {
  id: string
  invoice_number: string | null
  invoice_date: string | null
  service_date: string | null
  due_date: string | null
  issuer_name: string | null
  issuer_address: string | null
  issuer_vat_id: string | null
  recipient_name: string | null
  recipient_address: string | null
  recipient_vat_id: string | null
  iban: string | null
  currency: string | null
  /** Decimal strings, never numbers: a total is not a float. */
  net_amount: string | null
  tax_amount: string | null
  gross_amount: string | null
  order_number: string | null
  project_reference: string | null
  customer_number: string | null
  payment_reference: string | null
  notes: string | null
  validation_issues: ValidationIssue[]
  fields: InvoiceField[]
}

export interface AssignmentProposal {
  id: string
  proposed_customer_id: string | null
  proposed_customer_name: string | null
  proposed_project_id: string | null
  proposed_project_name: string | null
  customer_confidence: number
  project_confidence: number
  signals: Array<Record<string, unknown>>
  reasons: string[]
  conflicts: Array<Record<string, unknown>>
  review_status: ReviewStatus
  confirmed_customer_id: string | null
  confirmed_customer_name: string | null
  confirmed_project_id: string | null
  confirmed_project_name: string | null
  decided_at: string | null
  decision_note: string | null
}

export interface DocumentAnalysis {
  id: string
  attachment_id: string
  message_id: string
  version: number
  is_current: boolean
  document_type: DocumentType
  confidence: number
  classification_method: ClassificationMethod
  classification_signals: ClassificationSignal[]
  extraction_status: ExtractionStatus
  extraction_method: string | null
  extracted_text_chars: number
  /** A bounded excerpt; the full text stays on the server. */
  text_excerpt: string | null
  pipeline_version: string
  review_status: ReviewStatus
  requires_manual_review: boolean
  warnings: Array<Record<string, unknown>>
  analysed_at: string | null
  error_code: string | null
  error_message: string | null
}

export interface ArchiveRecord {
  id: string
  analysis_id: string
  attachment_id: string
  customer_id: string | null
  project_id: string | null
  status: ArchiveStatus
  storage_backend: string
  archived_at: string | null
  error_code: string | null
  error_message: string | null
  attempts: number
}

/**
 * Where a document would be filed, in business terms.
 *
 * No key, no path segments, no storage namespace: the server does not send
 * them, so there is nothing here to hide and nothing for the browser to
 * reassemble a path from.
 */
export interface ArchivePreview {
  customer_name: string | null
  project_name: string | null
  /** The archive category, e.g. "Rechnungen". */
  category: string
  /** The year it is filed under; null when no date is known. */
  period: string | null
  /** Opaque handle for this destination. Never rendered. */
  target_token: string
  storage_backend: string
  document_type: DocumentType
  invoice_number: string | null
  invoice_date: string | null
  gross_amount: string | null
  currency: string | null
  collision_expected: boolean
  duplicate_detected: boolean
  already_archived: boolean
  /** Everything that must be resolved before the release button unlocks. */
  blocking_reasons: string[]
  warnings: string[]
  releasable: boolean
}

/**
 * Where the automation stands on one document.
 *
 * `null` on a detail response is a real state - the document was never
 * evaluated - and not a missing value the client should paper over.
 */
export type DecisionState =
  | 'pending_processing'
  | 'processing'
  | 'ready_for_review'
  | 'ready_for_quick_approval'
  | 'auto_archivable'
  | 'archiving'
  | 'archived'
  | 'blocked'
  | 'failed'

/** One checked precondition, as `decisions.Gate.as_dict` serialises it. */
export interface DecisionGate {
  gate: string
  passed: boolean
  detail: string
  blocking: boolean
}

export interface DecisionDetail {
  state: DecisionState
  evaluated_mode: AutomationMode
  blocking_reasons: string[]
  warnings: string[]
  reasons: string[]
  gates: DecisionGate[]
  applied_rule_id: string | null
  applied_rule_version: number | null
  /** The number every mutation has to quote back. */
  lock_version: number
  stale: boolean
  locked: boolean
  lock_reason: string | null
  evaluated_at: string | null
}

export interface DocumentDetail {
  analysis: DocumentAnalysis
  attachment: DocumentAttachment
  invoice: InvoiceData | null
  assignment: AssignmentProposal | null
  archive: ArchiveRecord | null
  message_subject: string | null
  message_sender: string | null
  message_received_at: string | null
  mailbox_address: string | null
  decision: DecisionDetail | null
}

export interface ReviewQueueItem {
  analysis_id: string
  attachment_id: string
  message_id: string
  attachment_name: string
  message_subject: string | null
  message_sender: string | null
  received_at: string | null
  document_type: DocumentType
  confidence: number
  processing_status: AttachmentProcessingStatus
  review_status: ReviewStatus
  requires_manual_review: boolean
  invoice_number: string | null
  gross_amount: string | null
  currency: string | null
  proposed_customer_name: string | null
  proposed_project_name: string | null
  archive_status: ArchiveStatus | null
  warning_count: number

  /* ---- automation decision (phase 4 part 3) ----------------------------- */
  /** `null` for a document the automation never evaluated - a real state. */
  decision_state: DecisionState | null
  /** How many gates hold it back. The reasons live on the detail page. */
  blocking_reason_count: number
  applied_rule_id: string | null
  applied_rule_version: number | null
  /** The number a mutation on this row has to quote back. */
  lock_version: number | null
}

/**
 * What happened - or would happen - to one document in a release.
 *
 * The same shape in the preview and in the execution, because the server
 * computes both with the same code. `eligible` occurs in a preview only.
 */
export type ApprovalStatus =
  | 'eligible'
  | 'archived'
  | 'already_archived'
  | 'blocked'
  | 'stale'
  | 'failed'
  | 'not_found'

export interface DocumentApprovalResult {
  analysis_id: string
  status: ApprovalStatus
  code: string | null
  blocking_reasons: string[]
  warnings: string[]
  archive_record_id: string | null
  decision_state: DecisionState | null
  lock_version: number | null
  applied_rule_id: string | null
  applied_rule_version: number | null
}

export interface ApproveDocumentResponse extends DocumentApprovalResult {
  correlation_id: string | null
}

/**
 * The part of a rule the review workspace needs.
 *
 * Only what the queue filter and the "which rule decided this" line render -
 * the rule editor lives elsewhere and owns the full shape.
 */
export interface RuleSummary {
  id: string
  name: string
  status: 'draft' | 'active' | 'disabled' | 'paused_for_review'
  priority: number
  version: number
}

export interface BatchApprovalResponse {
  selected: number
  found: number
  eligible: number
  blocked: number
  archived: number
  already_archived: number
  failed: number
  not_found: number
  items: DocumentApprovalResult[]
  correlation_id: string | null
}

/* --------------------------------------------------- automation (P4/2) -- */

export type AutomationMode = 'safe' | 'assisted' | 'automatic'

export type JobType =
  | 'mailbox_sync'
  | 'attachment_discovery'
  | 'document_processing'
  | 'auto_archive'
  | 'backfill'

export type JobStatus =
  | 'pending'
  | 'leased'
  | 'succeeded'
  | 'failed'
  | 'dead'
  | 'cancelled'

export interface AutomationSettings {
  mode: AutomationMode
  /** Present only while the tenant is in automatic mode - the opt-in itself. */
  automatic_mode_confirmed_at: string | null
  sync_enabled: boolean
  sync_interval_minutes: number
  auto_process_attachments: boolean
  auto_archive_enabled: boolean
  require_project: boolean
  min_confidence: number
  rule_suggestions_enabled: boolean
  rule_suggestion_threshold: number
  /** The floor the product enforces regardless of what is configured. */
  effective_min_confidence: number
  minimum_sync_interval_minutes: number
  updated_at: string
}

export interface AutomationSettingsUpdate {
  mode?: AutomationMode
  confirm_automatic?: boolean
  sync_enabled?: boolean
  sync_interval_minutes?: number
  auto_process_attachments?: boolean
  auto_archive_enabled?: boolean
  require_project?: boolean
  min_confidence?: number
}

export interface MailboxSyncSummary {
  mailbox_id: string
  address: string
  processing_enabled: boolean
  last_sync_started_at: string | null
  last_successful_sync_at: string | null
  last_error_code: string | null
  running: boolean
  next_due_at: string | null
}

export interface AutomationStatus {
  mode: AutomationMode
  sync_enabled: boolean
  sync_interval_minutes: number
  worker_enabled: boolean
  worker_running: boolean
  worker: Record<string, unknown>
  mailboxes: MailboxSyncSummary[]
  job_counts: Record<string, number>
  pending_discovery: number
}

export interface ProcessingJob {
  id: string
  job_type: JobType
  status: JobStatus
  target_type: string
  target_id: string | null
  attempts: number
  max_attempts: number
  next_attempt_at: string
  started_at: string | null
  finished_at: string | null
  duration_ms: number | null
  result: Record<string, number>
  error_code: string | null
  error_message: string | null
  correlation_id: string | null
  created_at: string
  updated_at: string
}

export interface CommandResponse {
  accepted: boolean
  scheduled: number
  job_ids: string[]
  message: string
}

/* ------------------------------------------------------- global search -- */

export type SearchHitType = 'message' | 'document' | 'customer' | 'project' | 'mailbox'

export interface SearchHit {
  type: SearchHitType
  id: string
  title: string
  subtitle: string | null
  detail: string | null
  /** An in-application path, produced by the backend. Never an absolute URL. */
  path: string
}

export interface SearchResponse {
  query: string
  total: number
  /** Types the role may not read, so the UI can say so instead of showing nothing. */
  skipped_types: SearchHitType[]
  results: SearchHit[]
}

/* -------------------------------------------------------- notifications -- */

export type NotificationType =
  | 'import_completed'
  | 'import_failed'
  | 'document_needs_review'
  | 'document_ready_to_archive'
  | 'document_archived'
  | 'document_archive_failed'
  | 'connection_established'
  | 'connection_lost'
  | 'reauthorization_required'
  | 'automation_job_failed'

export type NotificationSeverity = 'info' | 'success' | 'warning' | 'error' | 'critical'

export interface Notification {
  id: string
  notification_type: NotificationType
  severity: NotificationSeverity
  title: string
  message: string
  entity_type: string | null
  entity_id: string | null
  action_path: string | null
  read_at: string | null
  created_at: string
}

export interface UnreadCountResponse {
  unread: number
}
