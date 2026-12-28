import { render, screen } from '@testing-library/react'

import { BlockForm, type BlockFormState } from './BlockForm'
import { orangeCtaGradient } from '../../../theme/colors'

// QA movil 2026-10-08: Desde y Hasta eran dos horas sin rotulo visible (solo
// aria-label); en el telefono no se sabia cual era cual.
const form: BlockFormState = {
  staff_id: '',
  date: null,
  starts_at: '13:00',
  ends_at: '14:00',
  reason: 'Almuerzo',
  recurrence: 'daily',
  recurrence_until: null
}

describe('BlockForm', () => {
  it('mantiene el escudo y una jerarquía secundaria de sentence case con superficie compacta', () => {
    const { container } = render(
      <BlockForm
        form={form}
        blockDate="2026-10-08"
        recurrenceUntil="2026-10-15"
        staffId="st-1"
        staffMembers={[{ id: 'st-1', displayName: 'Ana' }]}
        templates={[{ key: 'lunch', label: 'Almuerzo', reason: 'Almuerzo' }]}
        isEditing={false}
        occurrences={8}
        canSave
        onChange={jest.fn()}
        onSave={jest.fn()}
        onReset={jest.fn()}
      />
    )
    const heading = screen.getByRole('heading', { name: 'Bloqueos de agenda' })
    expect(heading).not.toHaveClass('uppercase', 'text-lg', 'font-black')
    expect(container.firstElementChild).toHaveClass('p-4')
    expect(container.querySelector('svg.lucide-shield-ban')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Almuerzo' })).toBeInTheDocument()
  })

  it.each([
    'Profesional',
    'Motivo interno',
    'Fecha',
    'Desde',
    'Hasta',
    'Recurrencia',
    'Repetir hasta'
  ])('%s tiene un rotulo visible asociado a su campo', (rotulo) => {
    render(
      <BlockForm
        form={form}
        blockDate="2026-10-08"
        recurrenceUntil="2026-10-15"
        staffId="st-1"
        staffMembers={[{ id: 'st-1', displayName: 'Ana' }]}
        templates={[]}
        isEditing={false}
        occurrences={8}
        canSave
        onChange={jest.fn()}
        onSave={jest.fn()}
        onReset={jest.fn()}
      />
    )
    const text = screen.getByText(rotulo, { selector: 'span' })
    const label = text.closest('label')
    expect(label).not.toBeNull()
    expect(screen.getByLabelText(rotulo)).toBe(label?.querySelector('input, select'))
  })

  it('Guardar bloqueo usa el naranja canonico del panel', () => {
    render(
      <BlockForm
        form={form}
        blockDate="2026-10-08"
        recurrenceUntil="2026-10-15"
        staffId="st-1"
        staffMembers={[{ id: 'st-1', displayName: 'Ana' }]}
        templates={[]}
        isEditing={false}
        occurrences={8}
        canSave
        onChange={jest.fn()}
        onSave={jest.fn()}
        onReset={jest.fn()}
      />
    )
    expect(screen.getByRole('button', { name: 'Guardar bloqueo' }).style.background).toBe(
      orangeCtaGradient
    )
  })
})
