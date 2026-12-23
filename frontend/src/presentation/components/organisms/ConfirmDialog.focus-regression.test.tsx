import { useState } from 'react'

import { fireEvent, render, screen } from '@testing-library/react'

import { ConfirmDialog } from './ConfirmDialog'

function StackedDialogs() {
  const [open, setOpen] = useState(true)
  return (
    <>
      <button type="button">Background</button>
      <div role="dialog" aria-modal="true">
        <button type="button">Cerrar detalle</button>
      </div>
      {open && (
        <ConfirmDialog
          message="¿Cancelar turno?"
          stackAboveDialogs
          onCancel={() => setOpen(false)}
          onConfirm={() => setOpen(false)}
        />
      )}
    </>
  )
}

it('Escape still closes the top confirmation when clicking text has left focus at body', () => {
  render(<StackedDialogs />)
  const cancel = screen.getByRole('button', { name: 'Cancelar' })
  expect(document.activeElement).toBe(cancel)
  cancel.blur()
  expect(document.activeElement).toBe(document.body)
  fireEvent.keyDown(document.body, { key: 'Escape' })
  expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument()
  expect(screen.getByRole('dialog')).toBeInTheDocument()
})

it('Tab cannot use native background tab order when top confirmation has lost focus', () => {
  render(<StackedDialogs />)
  const cancel = screen.getByRole('button', { name: 'Cancelar' })
  cancel.blur()
  expect(document.activeElement).toBe(document.body)
  const defaultNotPrevented = fireEvent.keyDown(document.body, { key: 'Tab' })
  expect(defaultNotPrevented).toBe(false)
  expect(screen.getByRole('alertdialog').contains(document.activeElement)).toBe(true)
})
