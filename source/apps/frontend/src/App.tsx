import { Navigate, Route, Routes } from 'react-router-dom'

import { AppLayout } from '@/components/AppLayout'
import { FullPageMessage } from '@/components/FullPageMessage'
import { ProtectedRoute, RequirePermission } from '@/auth/ProtectedRoute'
import { AuditPage } from '@/pages/AuditPage'
import { AutomationPage } from '@/pages/AutomationPage'
import { CustomersPage } from '@/pages/CustomersPage'
import { DashboardPage } from '@/pages/DashboardPage'
import { DocumentReviewPage } from '@/pages/DocumentReviewPage'
import { IntegrationsPage } from '@/pages/IntegrationsPage'
import { LoginPage } from '@/pages/LoginPage'
import { MailboxesPage } from '@/pages/MailboxesPage'
import { MessageDetailPage } from '@/pages/MessageDetailPage'
import { MessagesPage } from '@/pages/MessagesPage'
import { ProjectsPage } from '@/pages/ProjectsPage'
import { ReviewQueuePage } from '@/pages/ReviewQueuePage'
import { SettingsPage } from '@/pages/SettingsPage'
import { TenantSelectPage } from '@/pages/TenantSelectPage'
import { UsersPage } from '@/pages/UsersPage'

export function App(): JSX.Element {
  return (
    <Routes>
      <Route path="/login" element={<LoginPage />} />
      <Route path="/select-tenant" element={<TenantSelectPage />} />

      <Route
        element={
          <ProtectedRoute>
            <AppLayout />
          </ProtectedRoute>
        }
      >
        <Route index element={<DashboardPage />} />
        <Route
          path="customers"
          element={
            <RequirePermission permission="customer:read">
              <CustomersPage />
            </RequirePermission>
          }
        />
        <Route
          path="projects"
          element={
            <RequirePermission permission="project:read">
              <ProjectsPage />
            </RequirePermission>
          }
        />
        <Route
          path="mailboxes"
          element={
            <RequirePermission permission="mailbox:read">
              <MailboxesPage />
            </RequirePermission>
          }
        />
        <Route
          path="messages"
          element={
            <RequirePermission permission="message:read">
              <MessagesPage />
            </RequirePermission>
          }
        />
        <Route
          path="messages/:messageId"
          element={
            <RequirePermission permission="message:read">
              <MessageDetailPage />
            </RequirePermission>
          }
        />
        <Route
          path="automation"
          element={
            <RequirePermission permission="automation:read">
              <AutomationPage />
            </RequirePermission>
          }
        />
        <Route
          path="review"
          element={
            <RequirePermission permission="document:read">
              <ReviewQueuePage />
            </RequirePermission>
          }
        />
        <Route
          path="documents/:analysisId"
          element={
            <RequirePermission permission="document:read">
              <DocumentReviewPage />
            </RequirePermission>
          }
        />
        <Route
          path="users"
          element={
            <RequirePermission permission="membership:read">
              <UsersPage />
            </RequirePermission>
          }
        />
        <Route
          path="settings"
          element={
            <RequirePermission permission="settings:read">
              <SettingsPage />
            </RequirePermission>
          }
        />
        <Route
          path="integrations"
          element={
            <RequirePermission permission="integration:read">
              <IntegrationsPage />
            </RequirePermission>
          }
        />
        <Route
          path="audit"
          element={
            <RequirePermission permission="audit:read">
              <AuditPage />
            </RequirePermission>
          }
        />
      </Route>

      <Route
        path="/404"
        element={<FullPageMessage title="Seite nicht gefunden" />}
      />
      <Route path="*" element={<Navigate to="/404" replace />} />
    </Routes>
  )
}
