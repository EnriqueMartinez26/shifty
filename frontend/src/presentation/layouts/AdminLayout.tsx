import React, { useEffect, useRef, useState } from 'react'

import { Menu } from 'lucide-react'
import { Outlet, useLocation } from 'react-router'

import { colors2000s } from '../../theme/colors'
import { SubscriptionBanner } from '../components/molecules/SubscriptionBanner'
import LegalFooterLinks from '../components/navigation/LegalFooterLinks'
import NotificationsBell from '../components/navigation/NotificationsBell'
import Sidebar from '../components/navigation/Sidebar'
import { useStoreSettings, useStoreSubscription } from '../hooks/useStores'

/** El chip del encabezado deja de mentir "En linea": refleja el plan. */
const ESTADO_DEL_PLAN: Record<string, { label: string; color: string }> = {
  suspended: { label: 'Suspendida', color: '#dc2626' },
  past_due: { label: 'Vencida', color: '#d97706' },
  cancelled: { label: 'Cancelada', color: '#6b7280' }
}

const DESKTOP_QUERY = '(min-width: 1024px)'

const AdminLayout: React.FC = () => {
  const { data: subscription } = useStoreSubscription()
  const { data: store } = useStoreSettings()
  const estadoDelPlan = (subscription && ESTADO_DEL_PLAN[subscription.status]) ?? {
    label: 'En línea',
    color: '#22c55e'
  }
  // El sidebar es fixed+off-canvas por debajo de `lg`; a partir de ahi queda
  // siempre visible y este estado no se lee (Sidebar fuerza lg:translate-x-0).
  const [isSidebarOpen, setIsSidebarOpen] = useState(false)
  const sidebarRef = useRef<HTMLElement>(null)
  const navigationRef = useRef<HTMLElement>(null)
  const menuTriggerRef = useRef<HTMLButtonElement>(null)
  // Un elemento con `translate-x-full` sigue siendo tabulable aunque no se
  // vea: sin esto, un usuario de teclado con el drawer cerrado en mobile
  // podia tabular hacia links invisibles. `inert` los saca del arbol de
  // accesibilidad, pero solo cuando el drawer esta REALMENTE fuera de
  // pantalla (mobile + cerrado) - en desktop el sidebar siempre esta
  // visible y jamas debe quedar inert.
  const [isDesktop, setIsDesktop] = useState(
    () => typeof window !== 'undefined' && window.matchMedia(DESKTOP_QUERY).matches
  )
  const isMobileDrawerOpen = isSidebarOpen && !isDesktop
  const { pathname } = useLocation()
  const isMobileAgenda = !isDesktop && pathname === '/dashboard/calendar'
  const hasPlanWarning = Boolean(subscription && ESTADO_DEL_PLAN[subscription.status])

  useEffect(() => {
    const query = window.matchMedia(DESKTOP_QUERY)
    const onChange = () => {
      setIsDesktop(query.matches)
      if (query.matches) setIsSidebarOpen(false)
    }
    onChange()
    query.addEventListener('change', onChange)
    return () => query.removeEventListener('change', onChange)
  }, [])

  useEffect(() => {
    if (!isMobileDrawerOpen) return
    const navigation = navigationRef.current
    const firstNavigationControl = navigation?.querySelector<HTMLElement>(
      'a[href], button:not([disabled])'
    )
    if (firstNavigationControl) firstNavigationControl.focus()
    else navigation?.focus()
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.preventDefault()
        setIsSidebarOpen(false)
        return
      }
      if (event.key !== 'Tab') return
      const sidebar = sidebarRef.current
      if (!sidebar) return
      const controls = Array.from(
        sidebar.querySelectorAll<HTMLElement>(
          'a[href], button:not([disabled]), [tabindex]:not([tabindex="-1"])'
        )
      )
      const first = controls[0]
      const last = controls[controls.length - 1]
      if (!first || !last) return
      const active = document.activeElement
      if (active === navigation || !sidebar.contains(active)) {
        event.preventDefault()
        const target = event.shiftKey ? last : first
        target.focus()
      } else if (event.shiftKey && active === first) {
        event.preventDefault()
        last.focus()
      } else if (!event.shiftKey && active === last) {
        event.preventDefault()
        first.focus()
      }
    }
    document.addEventListener('keydown', onKeyDown)
    // Bloquea el scroll de fondo mientras el drawer esta abierto, patron
    // estandar de menus off-canvas.
    const previousOverflow = document.body.style.overflow
    const trigger = menuTriggerRef.current
    document.body.style.overflow = 'hidden'
    return () => {
      document.removeEventListener('keydown', onKeyDown)
      document.body.style.overflow = previousOverflow
      if (!window.matchMedia(DESKTOP_QUERY).matches) trigger?.focus()
    }
  }, [isMobileDrawerOpen])

  return (
    <div
      className="flex min-h-screen font-sans"
      style={{
        background: `linear-gradient(180deg, ${colors2000s.bg.primary} 0%, ${colors2000s.bg.secondary} 100%)`,
        color: colors2000s.text.primary
      }}
    >
      {isMobileDrawerOpen && (
        <div
          className="fixed inset-0 z-40 bg-black/40 lg:hidden"
          onClick={() => setIsSidebarOpen(false)}
          aria-hidden="true"
        />
      )}

      <Sidebar
        isOpen={isSidebarOpen}
        onNavigate={() => setIsSidebarOpen(false)}
        inert={!isMobileDrawerOpen && !isDesktop}
        isModal={isMobileDrawerOpen}
        containerRef={sidebarRef}
        navigationRef={navigationRef}
      />

      <main
        inert={isMobileDrawerOpen || undefined}
        className={`flex-1 lg:ml-64 min-w-0 ${isMobileAgenda ? 'p-3' : 'p-4 sm:p-6 lg:p-8'}`}
      >
        {/* `relative`: en el telefono el panel de la campana se ancla aca. */}
        <header
          className={`relative ${isMobileAgenda ? 'mb-2 grid grid-cols-[48px_minmax(0,1fr)_48px] items-center gap-0' : 'mb-6 flex flex-wrap items-center justify-between gap-4 lg:mb-10'}`}
        >
          <div className={`flex items-center gap-3 ${isMobileAgenda ? 'contents' : ''}`}>
            <button
              ref={menuTriggerRef}
              type="button"
              onClick={() => setIsSidebarOpen(true)}
              aria-label="Abrir menú de navegación"
              aria-expanded={isMobileDrawerOpen}
              aria-controls="admin-sidebar"
              className={`lg:hidden ${isMobileAgenda ? 'min-h-12 min-w-12 inline-flex items-center justify-center' : 'min-h-11 min-w-11'} p-2.5 rounded-xl flex-shrink-0 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-orange-600`}
              style={{
                ...(isMobileAgenda ? { minHeight: 48, minWidth: 48 } : {}),
                background: 'white',
                border: `1px solid ${colors2000s.border.default}`,
                boxShadow: colors2000s.shadows.insetDark,
                color: colors2000s.text.primary
              }}
            >
              <Menu size={20} />
            </button>
            {isMobileAgenda ? (
              <span
                className="absolute left-1/2 -translate-x-1/2 text-center text-xl font-bold"
                style={{ color: colors2000s.text.primary }}
              >
                Shifty
              </span>
            ) : (
              <div>
                <h1
                  className="text-xl sm:text-2xl font-bold tracking-tight mb-1"
                  style={{ color: colors2000s.orange.accent }}
                >
                  Bienvenido de nuevo
                </h1>
                <p className="text-sm" style={{ color: colors2000s.text.secondary }}>
                  Gestioná tus turnos, clientes y equipo en Shifty.
                </p>
              </div>
            )}
          </div>

          <div className={isMobileAgenda ? 'contents' : 'flex items-center gap-4'}>
            <div
              className={
                isMobileAgenda
                  ? 'col-start-3 row-start-1 flex items-center justify-center [&>div>button]:!inline-flex [&>div>button]:!items-center [&>div>button]:!justify-center [&>div>button]:!min-h-12 [&>div>button]:!min-w-12'
                  : ''
              }
            >
              <NotificationsBell />
            </div>
            <div
              className={
                isMobileAgenda
                  ? hasPlanWarning
                    ? 'col-span-3 row-start-2 mt-2 max-w-full justify-self-center rounded-xl px-4 py-2 text-sm font-bold'
                    : 'sr-only'
                  : 'rounded-xl px-4 py-2 text-sm font-bold'
              }
              style={{
                background: 'white',
                border: `1px solid ${colors2000s.border.default}`,
                boxShadow: colors2000s.shadows.insetDark,
                color: colors2000s.text.secondary
              }}
            >
              Estado: <span style={{ color: estadoDelPlan.color }}>{estadoDelPlan.label}</span>
            </div>
          </div>
        </header>

        <SubscriptionBanner subscription={subscription} storeName={store?.name} />

        <div className="relative duration-500">
          <Outlet />
        </div>

        <footer
          className="mt-12 pt-6"
          style={{ borderTop: `1px solid ${colors2000s.border.light}` }}
        >
          <LegalFooterLinks />
        </footer>
      </main>
    </div>
  )
}

export default AdminLayout
