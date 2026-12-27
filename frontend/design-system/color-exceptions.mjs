/**
 * Colors written outside src/theme/colors.ts that the lock tolerates.
 *
 * Each entry authorizes one exact color, in one file, an exact number of times:
 * using it once more fails, and removing one use forces lowering the number, so
 * the list only shrinks. A new entry needs the approval described in DESIGN.md;
 * it is never the way to make a red check pass.
 *
 * - `data`: business or user data, not interface colors. Permanent.
 * - `debt`: predates the lock (2026-12-26). Migrate it when touching the file.
 */
export const colorExceptionGroups = [
  {
    kind: 'data',
    reason:
      'Default color and swatches a store can pick for its services. They are stored values, not interface colors.',
    files: {
      'src/application/services/ServiceService.ts': {
        '#6366f1': 1
      },
      'src/domain/entities/Service.ts': {
        '#6366f1': 1
      },
      'src/presentation/components/organisms/ServiceFormModal.tsx': {
        '#3b82f6': 3,
        '#ff8c42': 1,
        '#10b981': 1,
        '#eab308': 1,
        '#8b5cf6': 1,
        '#ec4899': 1,
        '#ef4444': 1,
        '#71717a': 1
      }
    }
  },
  {
    kind: 'data',
    reason:
      'Store color: the value offered by default, the example shown to the superadmin and the #000000 that means "not chosen".',
    files: {
      'src/presentation/lib/brandTheme.ts': {
        '#000000': 1
      },
      'src/presentation/pages/SuperAdmin.tsx': {
        '#ff8c42': 1
      },
      'src/presentation/pages/superadmin/shared.ts': {
        '#ff8c42': 2
      }
    }
  },
  {
    kind: 'data',
    reason:
      'Output of the function that picks black or white text over a color configured by a store or a service.',
    files: {
      'src/presentation/lib/getContrastingForeground.ts': {
        '#000000': 1
      }
    }
  },
  {
    kind: 'debt',
    reason:
      'Tailwind gray, slate and zinc utilities that predate the lock. Migrate to text.* and border.* tokens; several are below AA.',
    files: {
      'src/presentation/components/error-boundary/ErrorBoundaryFallback.tsx': {
        'bg-slate-50': 1,
        'text-slate-900': 1,
        'border-slate-200': 1,
        'text-slate-600': 1,
        'bg-slate-900': 1,
        'bg-slate-700': 1
      },
      'src/presentation/components/molecules/ServiceAddonsEditor.tsx': {
        'text-gray-400': 3,
        'text-gray-500': 1
      },
      'src/presentation/components/molecules/UserSearchForm.tsx': {
        'text-gray-400': 1
      },
      'src/presentation/components/organisms/BlockForm.tsx': {
        'text-gray-600': 1
      },
      'src/presentation/components/organisms/BlockPreviewModal.tsx': {
        'text-gray-500': 4,
        'border-gray-300': 1,
        'bg-gray-100': 1,
        'divide-gray-100': 1,
        'border-gray-200': 1
      },
      'src/presentation/components/organisms/ConfirmDialog.tsx': {
        'text-gray-700': 1,
        'border-gray-200': 1,
        'text-gray-600': 1
      },
      'src/presentation/components/organisms/ReportAppointmentsTable.tsx': {
        'bg-zinc-50': 1
      },
      'src/presentation/components/organisms/ServiceFormModal.tsx': {
        'text-gray-800': 4,
        'text-gray-500': 3,
        'text-gray-400': 23
      },
      'src/presentation/components/organisms/StaffColumn.tsx': {
        'border-gray-50': 1,
        'border-gray-50/50': 1
      },
      'src/presentation/components/organisms/UserFormModal.tsx': {
        'text-gray-800': 1,
        'text-gray-500': 2,
        'text-gray-400': 6
      },
      'src/presentation/components/organisms/booking/BookingAddonsPicker.tsx': {
        'text-gray-400': 1,
        'text-gray-500': 2,
        'text-gray-800': 2
      },
      'src/presentation/components/organisms/booking/BookingConfirmationCard.tsx': {
        'text-gray-800': 1,
        'text-gray-700': 1
      },
      'src/presentation/components/organisms/booking/BookingNoEmailActions.tsx': {
        'text-gray-600': 1
      },
      'src/presentation/components/organisms/booking/BookingOtpSection.tsx': {
        'text-gray-500': 4
      },
      'src/presentation/components/organisms/booking/BookingPriceSummary.tsx': {
        'text-slate-700': 1,
        'text-slate-900': 1
      },
      'src/presentation/components/organisms/booking/BookingPriorDesign.tsx': {
        'text-gray-500': 1,
        'text-gray-700': 1
      },
      'src/presentation/components/organisms/booking/BookingStepConfirmation.tsx': {
        'text-gray-400': 9,
        'text-gray-500': 5
      },
      'src/presentation/components/organisms/booking/BookingStepDateTime.tsx': {
        'text-gray-500': 7,
        'bg-gray-300': 1
      },
      'src/presentation/components/organisms/booking/BookingStepService.tsx': {
        'text-gray-500': 3
      },
      'src/presentation/components/organisms/booking/BookingSuccess.tsx': {
        'text-gray-700': 5,
        'text-gray-500': 1,
        'text-gray-400': 5,
        'text-slate-600': 1,
        'text-slate-900': 1
      },
      'src/presentation/components/organisms/booking/WaitlistJoinForm.tsx': {
        'text-gray-500': 1
      },
      'src/presentation/components/organisms/calendar/AgendaDayView.tsx': {
        'text-gray-800': 1,
        'border-gray-50': 1
      },
      'src/presentation/components/organisms/calendar/AgendaToolbar.tsx': {
        'text-gray-600': 2
      },
      'src/presentation/components/organisms/settings/SettingsPaymentsTab.tsx': {
        'text-gray-500': 1
      },
      'src/presentation/containers/StaffManagementContainer.tsx': {
        'text-gray-400': 1
      },
      'src/presentation/containers/WaitlistContainer.tsx': {
        'text-gray-500': 7,
        'text-gray-300': 1,
        'text-gray-400': 2
      },
      'src/presentation/pages/Promotions.tsx': {
        'text-gray-400': 1
      },
      'src/presentation/pages/Reports.tsx': {
        'bg-zinc-50': 1
      }
    }
  },
  {
    kind: 'debt',
    reason:
      'Veil behind a modal dialog. The panel uses four opacities; unify them in one token before removing this group.',
    files: {
      'src/presentation/components/organisms/BlockPreviewModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/ConfirmDialog.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/ManualPaymentModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/NewAppointmentModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/RescheduleAppointmentModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/ServiceFormModal.tsx': {
        'bg-black/45': 1
      },
      'src/presentation/components/organisms/StaffFormModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/StaffScheduleModal.tsx': {
        'bg-black/40': 1
      },
      'src/presentation/components/organisms/SuperAdminFormModal.tsx': {
        'bg-black/50': 1
      },
      'src/presentation/components/organisms/UserFormModal.tsx': {
        'bg-black/45': 1
      },
      'src/presentation/components/organisms/calendar/AgendaAppointmentDetail.tsx': {
        'bg-black/60': 1
      },
      'src/presentation/layouts/AdminLayout.tsx': {
        'bg-black/40': 1
      }
    }
  },
  {
    kind: 'debt',
    reason:
      'Translucent white and black of bevels, shadows and raised surfaces that predate the lock. Migrate to shadows.*.',
    files: {
      'src/presentation/components/legacy/Icon2000s.tsx': {
        'rgba(255,255,255,0.85)': 1,
        'rgba(0,0,0,0.08)': 1,
        'rgba(0,0,0,0.12)': 1,
        'rgba(255,255,255,0.5)': 1,
        'rgba(255,255,255,0.4)': 1,
        'rgba(0,0,0,0.3)': 1
      },
      'src/presentation/components/molecules/ServiceAddonsEditor.tsx': {
        'rgba(255,255,255,0.6)': 1
      },
      'src/presentation/components/molecules/ToggleSwitch.tsx': {
        'rgba(0,0,0,0.2)': 1
      },
      'src/presentation/components/navigation/Sidebar.tsx': {
        'bg-white/20': 1,
        'rgba(255,255,255,0.6)': 1
      },
      'src/presentation/components/organisms/AuthShell.tsx': {
        'bg-white/20': 1
      },
      'src/presentation/components/organisms/ServiceFormModal.tsx': {
        'rgba(0,0,0,0.15)': 1,
        'rgba(0,0,0,0.1)': 1,
        'rgba(0,0,0,0.02)': 1
      },
      'src/presentation/components/organisms/StaffColumn.tsx': {
        'rgba(0,0,0,0.05)': 2,
        'rgba(255,255,255,0.8)': 1
      },
      'src/presentation/components/organisms/booking/BookingServicesBar.tsx': {
        'rgba(0,0,0,0.08)': 1
      },
      'src/presentation/components/organisms/booking/BookingStepConfirmation.tsx': {
        'rgba(255,255,255,0.55)': 1
      },
      'src/presentation/components/organisms/booking/BookingStepService.tsx': {
        'rgba(255,255,255,0.4)': 1,
        'rgba(255,255,255,0.15)': 1,
        'rgba(255,255,255,0.5)': 1,
        'rgba(255,255,255,0.3)': 1,
        'rgba(0,0,0,0.1)': 1
      },
      'src/presentation/components/organisms/booking/BookingSuccess.tsx': {
        'rgba(255,255,255,0.4)': 2
      },
      'src/presentation/components/organisms/booking/BookingWizardContainer.tsx': {
        'rgba(0,0,0,0.05)': 1,
        'rgba(0,0,0,0.1)': 1,
        'rgba(0,0,0,0.08)': 1,
        'rgba(255,255,255,0.8)': 1,
        'rgba(255,255,255,0)': 1,
        'rgba(255,255,255,0.4)': 1,
        'rgba(255,255,255,0.5)': 1,
        'rgba(255,255,255,0.7)': 1,
        'rgba(0,0,0,0.02)': 1
      },
      'src/presentation/components/organisms/calendar/AgendaDayView.tsx': {
        'bg-white/60': 1
      },
      'src/presentation/components/organisms/calendar/AgendaEventPill.tsx': {
        'rgba(0,0,0,0.05)': 1
      },
      'src/presentation/components/organisms/dashboard/AgendaList.tsx': {
        'rgba(255,255,255,0.68)': 1
      },
      'src/presentation/components/organisms/dashboard/HeroPanel.tsx': {
        'rgba(255,255,255,0.9)': 1
      },
      'src/presentation/components/organisms/dashboard/MetricCard.tsx': {
        'rgba(255,255,255,0.96)': 1,
        'rgba(255,255,255,0.82)': 1,
        'rgba(255,255,255,0.65)': 1,
        'rgba(255,255,255,0.74)': 1,
        'rgba(255,255,255,0.86)': 1
      },
      'src/presentation/components/organisms/dashboard/OperationPanel.tsx': {
        'rgba(255,255,255,0.72)': 1
      },
      'src/presentation/components/organisms/dashboard/OpportunityList.tsx': {
        'rgba(255,255,255,0.62)': 1
      },
      'src/presentation/components/organisms/dashboard/RankedList.tsx': {
        'rgba(255,255,255,0.65)': 1
      },
      'src/presentation/components/organisms/dashboard/SalesDonut.tsx': {
        'rgba(255,255,255,0.45)': 1,
        'rgba(255,255,255,0.96)': 1
      },
      'src/presentation/components/organisms/dashboard/SummaryMetricsPanel.tsx': {
        'rgba(255,255,255,0.76)': 1
      },
      'src/presentation/components/organisms/dashboard/TransactionsPanel.tsx': {
        'rgba(255,255,255,0.68)': 1
      },
      'src/presentation/components/organisms/dashboard/TrendChart.tsx': {
        'rgba(255,255,255,0.45)': 1,
        'rgba(255,255,255,0.96)': 1,
        'rgba(0,0,0,0.04)': 1
      },
      'src/presentation/components/organisms/dashboard/dashboardStyles.ts': {
        'rgba(255,255,255,0.72)': 1,
        'rgba(255,255,255,0.48)': 1,
        'rgba(255,255,255,0.45)': 1
      },
      'src/presentation/components/organisms/dashboard/toneTokens.ts': {
        'rgba(255,255,255,0.45)': 1
      },
      'src/presentation/layouts/SuperAdminLayout.tsx': {
        'bg-white/20': 1,
        'rgba(255,255,255,0.72)': 1
      },
      'src/presentation/pages/superadmin/palette.ts': {
        'rgba(255,255,255,0.24)': 1
      }
    }
  },
  {
    kind: 'debt',
    reason:
      'Translucent tints of the brand and status colors, written by hand before the lock. Migrate to tokens with alpha.',
    files: {
      'src/presentation/components/legacy/Icon2000s.tsx': {
        'rgba(255,140,66,0.7)': 1,
        'rgba(200,90,15,0.4)': 1
      },
      'src/presentation/components/navigation/NotificationsBell.tsx': {
        'rgba(255,140,66,0.08)': 1
      },
      'src/presentation/components/navigation/Sidebar.tsx': {
        'rgba(239,68,68,0.05)': 2,
        'rgba(239,68,68,0.12)': 1,
        'rgba(239,68,68,0.2)': 1
      },
      'src/presentation/components/organisms/AuthShell.tsx': {
        'rgba(200,90,15,0.3)': 1
      },
      'src/presentation/components/organisms/booking/BookingSuccess.tsx': {
        'rgba(217,119,6,0.3)': 1,
        'rgba(22,163,74,0.3)': 1
      },
      'src/presentation/components/organisms/booking/BookingWizardContainer.tsx': {
        'rgba(16,185,129,0.3)': 1
      },
      'src/presentation/components/organisms/dashboard/ErrorPanel.tsx': {
        'rgba(239,68,68,0.42)': 1
      },
      'src/presentation/components/organisms/dashboard/HeroPanel.tsx': {
        'rgba(255,140,66,0.18)': 1
      },
      'src/presentation/components/organisms/dashboard/RankedList.tsx': {
        'rgba(255,140,66,0.12)': 1
      },
      'src/presentation/components/organisms/dashboard/SalesDonut.tsx': {
        'rgba(255,140,66,0.12)': 1,
        'rgba(200,90,15,0.25)': 1
      },
      'src/presentation/components/organisms/dashboard/SectionHeader.tsx': {
        'rgba(255,140,66,0.12)': 1
      },
      'src/presentation/components/organisms/dashboard/TrendChart.tsx': {
        'rgba(255,140,66,0.12)': 1,
        'rgba(200,90,15,0.25)': 1
      },
      'src/presentation/components/organisms/dashboard/dashboardStyles.ts': {
        'rgba(255,140,66,0.12)': 1
      },
      'src/presentation/components/organisms/dashboard/toneTokens.ts': {
        'rgba(255,140,66,0.12)': 1,
        'rgba(16,185,129,0.45)': 1,
        'rgba(16,185,129,0.1)': 1,
        'rgba(245,158,11,0.42)': 1,
        'rgba(245,158,11,0.12)': 1,
        'rgba(239,68,68,0.38)': 1,
        'rgba(239,68,68,0.1)': 1
      },
      'src/presentation/layouts/SuperAdminLayout.tsx': {
        'rgba(230,126,34,0.10)': 1,
        'rgba(239,68,68,0.05)': 1
      },
      'src/presentation/pages/SuperAdminUi.tsx': {
        'rgba(239,68,68,0.06)': 1
      },
      'src/presentation/pages/superadmin/palette.ts': {
        'rgba(230,126,34,0.22)': 1
      }
    }
  },
  {
    kind: 'debt',
    reason:
      'Status and surface colors written by hand before the lock. Migrate to status.*, bg.* and orange.* tokens.',
    files: {
      'src/presentation/components/legacy/Icon2000s.tsx': {
        '#7a7a7a': 1,
        '#c85a0f': 1,
        '#b0b0b0': 1
      },
      'src/presentation/components/molecules/ClientWhatsAppButton.tsx': {
        'border-green-200': 1
      },
      'src/presentation/components/molecules/CollectionAppointmentCard.tsx': {
        '#f3f4f6': 2
      },
      'src/presentation/components/molecules/LedgerMovementItem.tsx': {
        '#f3f4f6': 1
      },
      'src/presentation/components/molecules/NoEmailCancelNudge.tsx': {
        '#f0fdf4': 1,
        '#bbf7d0': 1,
        '#166534': 1,
        'border-green-300': 1
      },
      'src/presentation/components/molecules/ServiceAddonsEditor.tsx': {
        '#e5e7eb': 1
      },
      'src/presentation/components/navigation/Sidebar.tsx': {
        '#ef4444': 2
      },
      'src/presentation/components/organisms/ManualPaymentModal.tsx': {
        '#fff1f2': 1,
        '#be123c': 2
      },
      'src/presentation/components/organisms/RescheduleAppointmentModal.tsx': {
        '#fff7ed': 1,
        '#c2410c': 1
      },
      'src/presentation/components/organisms/ServiceFormModal.tsx': {
        '#10b981': 1
      },
      'src/presentation/components/organisms/StaffColumn.tsx': {
        '#fff7ed': 1,
        '#fed7aa': 1,
        '#fb923c': 1,
        '#c2410c': 1
      },
      'src/presentation/components/organisms/StaffFormModal.tsx': {
        '#fff1f2': 1,
        '#be123c': 1,
        '#3b82f6': 1,
        '#2563eb': 1,
        '#fffbeb': 1,
        '#92400e': 1
      },
      'src/presentation/components/organisms/StaffScheduleModal.tsx': {
        '#fff1f2': 1,
        '#be123c': 1
      },
      'src/presentation/components/organisms/booking/BookingAddonsPicker.tsx': {
        '#e5e7eb': 1,
        '#f3f4f6': 1
      },
      'src/presentation/components/organisms/booking/BookingConfirmationCard.tsx': {
        '#e5e7eb': 1
      },
      'src/presentation/components/organisms/booking/BookingNoEmailActions.tsx': {
        '#fff7ed': 1,
        '#fed7aa': 1,
        '#9a3412': 1
      },
      'src/presentation/components/organisms/booking/BookingPriceSummary.tsx': {
        '#f8fafc': 1,
        '#cbd5e1': 2
      },
      'src/presentation/components/organisms/booking/BookingStepConfirmation.tsx': {
        '#e5e7eb': 1,
        '#eff6ff': 1,
        '#bfdbfe': 1,
        '#1e3a8a': 1
      },
      'src/presentation/components/organisms/booking/BookingStepService.tsx': {
        '#f3f4f6': 1
      },
      'src/presentation/components/organisms/booking/BookingSuccess.tsx': {
        '#f8fafc': 1,
        '#cbd5e1': 1,
        '#fff7ed': 1,
        '#fed7aa': 1
      },
      'src/presentation/components/organisms/dashboard/ErrorPanel.tsx': {
        '#d13b3b': 1
      },
      'src/presentation/components/organisms/dashboard/toneTokens.ts': {
        '#0f9f6e': 1,
        '#b76a00': 1,
        '#d13b3b': 1
      },
      'src/presentation/containers/WaitlistContainer.tsx': {
        '#fef3c7': 1,
        '#ecfdf5': 1,
        '#92400e': 1,
        '#166534': 1,
        'border-green-200': 1,
        'text-blue-700': 1,
        'border-blue-200': 1
      },
      'src/presentation/layouts/AdminLayout.tsx': {
        '#dc2626': 1,
        '#d97706': 1,
        '#6b7280': 1,
        '#22c55e': 1
      },
      'src/presentation/layouts/SuperAdminLayout.tsx': {
        'rgba(245,245,245,0.92)': 1,
        '#ef4444': 1
      },
      'src/presentation/pages/Login.tsx': {
        '#ffeeee': 1,
        '#ffcccc': 1,
        '#cc0000': 2
      },
      'src/presentation/pages/Promotions.tsx': {
        '#ecfdf5': 1,
        '#f3f4f6': 1,
        '#15803d': 1,
        '#6b7280': 1
      },
      'src/presentation/pages/Reports.tsx': {
        '#10b981': 1,
        '#059669': 2,
        '#3b82f6': 1,
        '#2563eb': 2
      },
      'src/presentation/pages/SuperAdmin.tsx': {
        '#ecfdf5': 1,
        '#bbf7d0': 1,
        '#15803d': 1,
        '#fff7ed': 1,
        '#fed7aa': 1,
        '#c2410c': 1,
        '#fff1f2': 1,
        '#fecdd3': 1,
        '#be123c': 1
      },
      'src/presentation/pages/SuperAdminUi.tsx': {
        '#b91c1c': 1
      },
      'src/presentation/pages/superadmin/StoresSection.tsx': {
        '#dc2626': 1,
        '#d97706': 1
      },
      'src/presentation/pages/superadmin/TenantUsersSection.tsx': {
        '#be123c': 1
      },
      'src/presentation/pages/superadmin/palette.ts': {
        '#fff7ed': 1
      }
    }
  }
]

/** Same contract for stylesheets, HTML shells and the manifest. */
export const staticSurfaceExceptions = {
  // Splash background of the installed app, black since the manifest exists.
  'public/manifest.webmanifest': ['#000000']
}
