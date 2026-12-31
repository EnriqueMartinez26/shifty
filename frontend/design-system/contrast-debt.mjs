/**
 * Text and background pairs that were already below AA when the lock was
 * introduced (2026-12-26). They are defects to fix, NOT approved exceptions: the
 * only one is the brand ramp with white text (D-20261029-01, DESIGN.md).
 *
 * Each entry is `file: { '<element>:state text on background at opacity = ratio': elements }`,
 * with the worst ratio of a gradient. The count is exact, so the list only
 * shrinks, and `npm run design:debt` compares it with the base of the pull request.
 */
export const contrastDebt = {
  'src/presentation/components/molecules/ServiceAddonsEditor.tsx': {
    '<label> #99a1af on #ffffff = 2.60': 4,
    '<p> #99a1af on #ffffff = 2.60': 2
  },
  'src/presentation/components/molecules/ServiceCard.tsx': {
    '<span> #5c5c5c on #ffffff at 0.6 = 2.71': 1,
    '<div> (icon or container) #000000 on #ffba8e at 0.6 = 3.46': 1,
    '<div> (icon or container) #ffffff on #ff8c42 = 2.31': 1,
    '<div> (icon or container) #ffffff on #ffba8e at 0.6 = 1.66': 1,
    '<h3> #404040 on #f9f9f9>#f3f3f3 at 0.6 = 3.01': 1,
    '<p> #5c5c5c on #f9f9f9>#f3f3f3 at 0.6 = 2.44': 1,
    '<p> #92400e on #fffdf3 at 0.6 = 2.86': 1,
    '<p> #5c5c5c on #ffffff at 0.6 = 2.71': 2,
    '<p> #404040 on #ffffff at 0.6 = 3.35': 2,
    '<button> #404040 on #f9f9f9>#f3f3f3 at 0.6 = 3.01': 1,
    '<button> #166534 on #f9f9f9>#f3f3f3 at 0.6 = 2.60': 1
  },
  'src/presentation/components/navigation/LegalFooterLinks.tsx': {
    '<span> #b0b0b0 on #ffffff = 2.17': 3
  },
  'src/presentation/components/navigation/Sidebar.tsx': {
    '<button> (icon or container) #ef4444 on #f5ecec>#ebe3e3 = 2.97': 1,
    '<span> #ef4444 on #f5ecec>#ebe3e3 = 2.97': 1
  },
  'src/presentation/components/organisms/BlockPreviewModal.tsx': {
    '<button>:hover (icon or container) #6a7282 on #f3f4f6 = 4.39': 1
  },
  'src/presentation/components/organisms/ReportAppointmentsTable.tsx': {
    '<thead> (icon or container) #5c5c5c on #eaeaea at 0.6 = 2.25': 1,
    '<th> #5c5c5c on #eaeaea at 0.6 = 2.25': 6,
    '<td> #404040 on #ffffff at 0.6 = 3.35': 3,
    '<span> #5c5c5c on #f1f1f1 at 0.6 = 2.40': 1,
    '<td> #5c5c5c on #ffffff at 0.6 = 2.71': 3
  },
  'src/presentation/components/organisms/ServiceFormModal.tsx': {
    '<label> #99a1af on #f5f5f5>#ebebeb = 2.18': 12,
    '<p> #99a1af on #f5f5f5>#ebebeb = 2.18': 7,
    '<label> #6a7282 on #f5f5f5>#ebebeb = 4.06': 1,
    '<p> #99a1af on #e8e8e8>#f5f5f5 = 2.12': 1,
    '<span> #10b981 on #ffffff = 2.54': 1,
    '<p> #99a1af on #ffffff = 2.60': 2
  },
  'src/presentation/components/organisms/StaffFormModal.tsx': {
    '<div> (icon or container) #ffffff on #3b82f6>#2563eb = 3.68': 1,
    '<span> #ffffff on #ff8c42>#e67e22 at 0.8 = 1.96': 1,
    '<p> #ffffff on #ff8c42>#e67e22 at 0.8 = 1.96': 1
  },
  'src/presentation/components/organisms/StaffScheduleModal.tsx': {
    '<button> (icon or container) #ef4444 on #f5f5f5>#ebebeb = 3.16': 1
  },
  'src/presentation/components/organisms/UserFormModal.tsx': {
    '<label> #99a1af on #f5f5f5>#ebebeb = 2.18': 6
  },
  'src/presentation/components/organisms/booking/BookingAddonsPicker.tsx': {
    '<h3> #99a1af on #ffffff = 2.60': 1
  },
  'src/presentation/components/organisms/booking/BookingStepConfirmation.tsx': {
    '<p> #99a1af on #ffffff = 2.60': 2,
    '<label> #99a1af on #ffffff = 2.60': 3
  },
  'src/presentation/components/organisms/booking/BookingStepDateTime.tsx': {
    '<span> #6a7282 on #ffffff at 0.8 = 3.28': 1
  },
  'src/presentation/components/organisms/booking/BookingStepService.tsx': {
    '<div> (icon or container) #ffffff on #ffba8e>#ea9143 = 1.66': 1,
    '<p> #5c5c5c on #ff8c42>#e67e22 = 2.35': 1
  },
  'src/presentation/components/organisms/booking/BookingSuccess.tsx': {
    '<div> (icon or container) #ffffff on #eab308>#b76a00 = 1.92': 1,
    '<div> (icon or container) #ffffff on #10b981>#0f9f6e = 2.54': 1,
    '<h3> #99a1af on #ffffff = 2.60': 1,
    '<p> #99a1af on #ffffff = 2.60': 4
  },
  'src/presentation/components/organisms/booking/BookingWizardContainer.tsx': {
    '<div> #ffffff on #10b981>#0f9f6e = 2.54': 1,
    '<span> #0f9f6e on #ffffff = 3.38': 1
  },
  'src/presentation/components/organisms/dashboard/ActionList.tsx': {
    '<em> #0f9f6e on #e7f8f2 = 3.08': 1,
    '<em> #b76a00 on #fef3e2 = 3.78': 1,
    '<em> #d13b3b on #fdecec = 4.19': 1
  },
  'src/presentation/components/organisms/dashboard/AgendaList.tsx': {
    '<span> #0f9f6e on #e7f8f2 = 3.08': 2,
    '<span> #b76a00 on #fef3e2 = 3.78': 2,
    '<span> #d13b3b on #fdecec = 4.19': 2,
    '<time> #0f9f6e on #e7f8f2 = 3.08': 1,
    '<time> #b76a00 on #fef3e2 = 3.78': 1,
    '<time> #d13b3b on #fdecec = 4.19': 1
  },
  'src/presentation/components/organisms/dashboard/DashboardSignalCard.tsx': {
    '<strong> #0f9f6e on #e7f8f2 = 3.08': 1,
    '<strong> #b76a00 on #fef3e2 = 3.78': 1,
    '<strong> #d13b3b on #fdecec = 4.19': 1
  },
  'src/presentation/components/organisms/dashboard/ErrorPanel.tsx': {
    '<div> #d13b3b on #f5f5f5>#ebebeb = 4.00': 1
  },
  'src/presentation/components/organisms/dashboard/HealthPill.tsx': {
    '<strong> #0f9f6e on #e7f8f2 = 3.08': 1,
    '<strong> #b76a00 on #fef3e2 = 3.78': 1,
    '<strong> #d13b3b on #fdecec = 4.19': 1
  },
  'src/presentation/components/organisms/dashboard/MetricCard.tsx': {
    '<span> #0f9f6e on #ffffff>#fefffe = 3.37': 1,
    '<span> #0f9f6e on #ffffff = 3.38': 3,
    '<span> #b76a00 on #ffffff>#fffefe = 4.12': 1,
    '<span> #b76a00 on #ffffff = 4.14': 3,
    '<span> #0f9f6e on #ffffff>#feffff = 3.38': 1,
    '<span> #b76a00 on #ffffff>#fffffe = 4.13': 1,
    '<span> #0f9f6e on #fefffe>#fbfefd = 3.33': 1,
    '<span> #b76a00 on #fffffe>#fffdfa = 4.07': 1
  },
  'src/presentation/components/organisms/dashboard/OpportunityList.tsx': {
    '<button> #0f9f6e on #f5f5f5>#ebebeb = 2.84': 1,
    '<button> #b76a00 on #f5f5f5>#ebebeb = 3.47': 1,
    '<button> #d13b3b on #f5f5f5>#ebebeb = 4.00': 1
  },
  'src/presentation/components/organisms/dashboard/TransactionsPanel.tsx': {
    '<span> #0f9f6e on #e4f5f0>#e1f2ed = 2.93': 1,
    '<span> #b76a00 on #fbf1df>#f8eedc = 3.59': 1,
    '<span> #d13b3b on #fbe9e9>#f8e7e7 = 3.98': 1
  },
  'src/presentation/components/organisms/settings/SettingsIdentityTab.tsx': {
    '<span> #404040 on #ffffff at 0.3 = 1.71': 1
  },
  'src/presentation/containers/WaitlistContainer.tsx': {
    '<p> #99a1af on #ffffff = 2.60': 2
  },
  'src/presentation/layouts/AdminLayout.tsx': {
    '<span> #d97706 on #ffffff = 3.19': 1,
    '<span> #22c55e on #ffffff = 2.28': 1
  },
  'src/presentation/layouts/SuperAdminLayout.tsx': {
    '<button> #ef4444 on #f3eae9>#f3eaea = 3.18': 1
  },
  'src/presentation/pages/Payments.tsx': {
    '<p> #ef4444 on #ffffff = 3.76': 1,
    '<p> #0f9f6e on #ffffff = 3.38': 1
  },
  'src/presentation/pages/Promotions.tsx': {
    '<p> #99a1af on #ffffff = 2.60': 1,
    '<span> #6b7280 on #f3f4f6 = 4.39': 1
  },
  'src/presentation/pages/Reports.tsx': {
    '<button> #ffffff on #10b981>#059669 = 2.54': 1,
    '<button> #ffffff on #3b82f6>#2563eb = 3.68': 1
  },
  'src/presentation/pages/superadmin/StoresSection.tsx': {
    '<span> #d97706 on #fff7ed = 3.00': 1,
    '<span> #d97706 on #ffffff = 3.19': 1
  }
}

/** Disabled controls. WCAG 1.4.3 exempts them; the reviewer checks that they are still disabled. */
export const inactiveControls = {
  'src/presentation/components/organisms/ServiceFormModal.tsx': {
    '<label> #404040 on #f5f5f5>#ebebeb at 0.5 = 2.50': 1,
    '<input> #404040 on #f5f5f5>#ebebeb at 0.5 = 2.50': 1
  },
  'src/presentation/components/organisms/StoreLoadError.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/presentation/components/organisms/UserFormModal.tsx': {
    '<input> #404040 on #ececec>#e9e9e9 at 0.7 = 3.83': 1
  },
  'src/presentation/components/organisms/booking/BookingConfirmationCard.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/presentation/components/organisms/settings/SettingsIdentityTab.tsx': {
    '<label> #404040 on #fafafa>#f5f5f5 at 0.5 = 2.41': 1,
    '<input> #404040 on #fafafa>#f5f5f5 at 0.5 = 2.41': 1
  },
  'src/presentation/pages/ForgotPassword.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/presentation/pages/Login.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/presentation/pages/ResetPassword.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/presentation/pages/Unsubscribe.tsx': {
    '<button> #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  },
  'src/theme/colors.ts': {
    'style object #b0b0b0 on #e8e8e8>#dcdcdc = 1.58': 1
  }
}

/**
 * Elements whose pair depends on a runtime value (the color of a service or a
 * store), on code the analysis cannot follow or on a background of another file.
 * Not verified: a person reviews them.
 */
export const unreadablePairs = {
  'src/presentation/components/legacy/Icon2000s.tsx': {
    '<svg> (icon or container)': 1
  },
  'src/presentation/components/molecules/ServiceCard.tsx': {
    '<div> (icon or container)': 1
  },
  'src/presentation/components/organisms/ServiceFormModal.tsx': {
    '<div> (icon or container)': 1,
    '<p>': 1
  },
  'src/presentation/components/organisms/StaffColumn.tsx': {
    '<button> (icon or container)': 1,
    '<p>': 2
  },
  'src/presentation/components/organisms/calendar/AgendaEventPill.tsx': {
    '<p> (icon or container)': 1,
    '<span>': 1,
    '<StatusBadge> (icon or container)': 2,
    '<p>': 2
  },
  'src/presentation/components/organisms/storefront/StoreLogo.tsx': {
    '<span>': 1
  },
  'src/presentation/lib/surfaceStyles.ts': {
    'style object': 1
  }
}
