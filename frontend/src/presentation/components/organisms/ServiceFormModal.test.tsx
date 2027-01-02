import { fireEvent, render, screen, waitFor } from '@testing-library/react'

import { Service } from '@domain/entities/Service'
import type { IServiceRepository } from '@domain/repositories/IServiceRepository'

import { serviceService, ServiceService } from '@application/services/ServiceService'

import { ValidationError } from '@shared/errors/ValidationError'

import { ServiceFormModal } from './ServiceFormModal'

// ServiceService.ts arma su singleton con el apiClient real (runtime-env /
// import.meta, que ts-jest no compila): se mockea el cliente HTTP.
jest.mock('@infrastructure/http/client', () => ({
  __esModule: true,
  default: { post: jest.fn(), patch: jest.fn() }
}))

/**
 * El riesgo de F10-03 no es "falta un campo": es que el formulario de edicion
 * arranque en los defaults y guardar APAGUE una seña ya configurada, dejando
 * de cobrarle a la tienda. Toda la proteccion vive en el `useEffect` que carga
 * los valores reales, asi que es lo que se prueba aca: montando el componente,
 * no armando a mano el payload que el mapper despues copia.
 */
const servicioConSena = () =>
  Service.fromPrimitives({
    id: 'svc_1',
    name: 'Corte premium',
    description: 'Con lavado',
    duration_minutes: 45,
    price: 12000,
    color: '#3b82f6',
    image_url: null,
    youtube_trailer_url: null,
    is_active: true,
    deposit_mode: 'required',
    deposit_type: 'percent',
    deposit_amount: 50
  })

// La imagen no es lo que prueban los casos de sena: dobles que no se llaman.
const sinImagen = () => ({ onUploadImage: jest.fn(), onRemoveImage: jest.fn() })

const montoDeSena = () => screen.getByLabelText<HTMLInputElement>(/Porcentaje \(%\)|Monto fijo/)

describe('ServiceFormModal — precio del servicio', () => {
  const renderForm = (editingService?: Service) => {
    const response = {
      data: { ...servicioConSena().toPrimitives(), public_id: 'svc_1' }
    }
    const {
      default: { post, patch }
    } = jest.requireMock<{ default: { post: jest.Mock; patch: jest.Mock } }>(
      '@infrastructure/http/client'
    )
    post.mockReset().mockResolvedValue(response)
    patch.mockReset().mockResolvedValue(response)
    const close = jest.fn()

    render(
      <ServiceFormModal
        isOpen
        onClose={close}
        onSubmit={async (data) => {
          if (editingService) {
            await serviceService.updateService(editingService.id, data)
          } else {
            await serviceService.createService(data)
          }
        }}
        editingService={editingService}
        {...sinImagen()}
      />
    )

    if (!editingService) {
      fireEvent.change(screen.getByPlaceholderText('Ej: Corte de Cabello Premium'), {
        target: { value: 'Corte' }
      })
    }

    const input = screen.getByLabelText<HTMLInputElement>('Precio ($)')
    const submit = () =>
      fireEvent.click(
        screen.getByRole('button', {
          name: editingService ? /Guardar Cambios/i : /Crear Servicio/i
        })
      )

    return { input, submit, write: editingService ? patch : post, close }
  }

  it.each([
    ['7200', 7200, '$ 7.200'],
    ['7.200', 7200, '$ 7.200'],
    ['$ 7.200', 7200, '$ 7.200'],
    ['$ 7.200,50', 7200.5, '$ 7.200,50'],
    ['0', 0, '$ 0'],
    ['10.000.000', 10_000_000, '$ 10.000.000']
  ])('manda "%s" como %d en el POST sin modificar lo escrito', async (text, expected, preview) => {
    const { input, submit, write, close } = renderForm()
    fireEvent.change(input, { target: { value: text } })
    expect(input.value).toBe(text)
    expect(screen.getByText(preview)).toBeInTheDocument()
    submit()

    await waitFor(() => expect(close).toHaveBeenCalledTimes(1))
    expect(write).toHaveBeenCalledTimes(1)
    expect(write).toHaveBeenCalledWith('/services/', expect.objectContaining({ price: expected }))
  })

  it.each([
    [null, 12000.79],
    ['$ 7.200,05', 7200.05],
    ['0', 0]
  ])('manda "%s" como %d en el PATCH preservando un precio existente', async (text, expected) => {
    const service = Service.fromPrimitives({ ...servicioConSena().toPrimitives(), price: 12000.79 })
    const { input, submit, write, close } = renderForm(service)

    expect(input.value).toBe('12000,79')
    if (text !== null) {
      fireEvent.change(input, { target: { value: text } })
      expect(input.value).toBe(text)
    }
    submit()

    await waitFor(() => expect(close).toHaveBeenCalledTimes(1))
    expect(write).toHaveBeenCalledTimes(1)
    expect(write).toHaveBeenCalledWith(
      '/services/svc_1',
      expect.objectContaining({ price: expected })
    )
  })

  it.each([
    ['abc', /punto de miles y coma decimal/i],
    ['7.2', /punto de miles y coma decimal/i],
    ['7.200,505', /punto de miles y coma decimal/i],
    ['-1', /punto de miles y coma decimal/i],
    ['10.000.000,01', /0 a 10.000.000/i],
    ['', /Ingresá el importe/i]
  ])('rechaza "%s" sin enviar ni cambiar el precio', (text, message) => {
    const { input, submit, write, close } = renderForm(servicioConSena())
    fireEvent.change(input, { target: { value: text } })
    submit()

    const error = screen.getByRole('alert')
    expect(error).toHaveTextContent(message)
    expect(document.activeElement).toBe(error)
    expect(input).toHaveAttribute('aria-describedby', error.id)
    expect(input).toHaveAttribute('aria-invalid', 'true')
    expect(input.value).toBe(text)
    expect(screen.getByText('—')).toBeInTheDocument()
    expect(write).not.toHaveBeenCalled()
    expect(close).not.toHaveBeenCalled()
  })
})

describe('ServiceFormModal — politica de sena', () => {
  it('al editar, los controles arrancan con la sena REAL del servicio', () => {
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={jest.fn()}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    expect(screen.getByDisplayValue('Corte premium')).toBeInTheDocument()
    // Si esto diera 'none'/'percent'/vacio, guardar apagaria la sena.
    expect(screen.getByLabelText<HTMLSelectElement>(/Modo/i).value).toBe('required')
    expect(screen.getByLabelText<HTMLSelectElement>(/Tipo/i).value).toBe('percent')
    expect(montoDeSena().value).toBe('50')
  })

  it('cambiar solo el nombre manda la sena intacta', async () => {
    // El escenario exacto que la auditoria marca como riesgo: el dueño entra a
    // corregir el nombre y no toca la sena.
    const onSubmit = jest.fn().mockResolvedValue(undefined)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByDisplayValue('Corte premium'), {
      target: { value: 'Corte premium plus' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0]?.[0]).toMatchObject({
      name: 'Corte premium plus',
      depositMode: 'required',
      depositType: 'percent',
      depositAmount: 50
    })
  })

  it('un servicio nuevo arranca sin sena', () => {
    render(<ServiceFormModal isOpen onClose={jest.fn()} onSubmit={jest.fn()} {...sinImagen()} />)

    expect(screen.getByLabelText<HTMLSelectElement>(/Modo/i).value).toBe('none')
    // Con la sena apagada no se pide ni tipo ni monto.
    expect(screen.queryByLabelText(/Porcentaje \(%\)|Monto fijo/)).not.toBeInTheDocument()
  })
})

/**
 * D-20260930-09 (2026-10-01): el formulario rechaza lo que el backend
 * rechaza, al crear y al editar, y dice POR QUE. Antes el alta mostraba
 * "No se pudo guardar" (BaseService envuelve el ZodError en un Error plano) y
 * la edicion no validaba nada: un porcentaje de 150 viajaba y volvia 422.
 * Se arma con el ServiceService real sobre un repositorio doble: lo que se
 * prueba es el camino formulario -> servicio -> mensaje.
 */
describe('ServiceFormModal — motivo del rechazo (D-20260930-09)', () => {
  const repositorio = () =>
    ({
      findAll: jest.fn(),
      findById: jest.fn(),
      create: jest.fn().mockImplementation(async (created: Service) => created),
      update: jest.fn().mockImplementation(async () => servicioConSena()),
      delete: jest.fn(),
      uploadImage: jest.fn(),
      removeImage: jest.fn()
    }) as jest.Mocked<IServiceRepository>

  it('al crear con una descripcion de 1001 caracteres muestra ese motivo y no llama a la API', async () => {
    // 2026-10-01: el alta rechazaba en el cliente pero mostraba "No se pudo
    // guardar", sin decir que campo corregir.
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.createService(data)
        }}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByPlaceholderText('Ej: Corte de Cabello Premium'), {
      target: { value: 'Corte' }
    })
    fireEvent.change(screen.getByPlaceholderText('Describí qué incluye el servicio...'), {
      target: { value: 'a'.repeat(1001) }
    })
    fireEvent.click(screen.getByRole('button', { name: /Crear Servicio/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'La descripción no puede superar los 1000 caracteres'
    )
    expect(screen.queryByText('No se pudo guardar')).not.toBeInTheDocument()
    expect(repo.create).not.toHaveBeenCalled()
  })

  it('al editar con un porcentaje de 150 muestra el motivo y no llama a la API', async () => {
    // 2026-10-01: la edicion no validaba en el cliente; el PATCH con 150%
    // salia y el backend lo rechazaba ("un porcentaje de sena no puede
    // superar 100"), igual que la base (ck_services_deposit_percent_max).
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.updateService('svc_1', data)
        }}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    fireEvent.change(montoDeSena(), { target: { value: '150' } })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'El porcentaje de la seña no puede superar 100'
    )
    expect(repo.update).not.toHaveBeenCalled()
  })

  // 2026-10-02, QA en navegador (S\43): el motivo se pintaba arriba del
  // formulario, a top=-299px dentro del modal: el dueno no lo veia.
  it('un porcentaje de mas de 100 se avisa junto al campo y el motivo se lleva a la vista', async () => {
    const scrollIntoView = jest.fn()
    Element.prototype.scrollIntoView = scrollIntoView
    const service = new ServiceService(repositorio())
    try {
      render(
        <ServiceFormModal
          isOpen
          onClose={jest.fn()}
          onSubmit={async (data) => {
            await service.updateService('svc_1', data)
          }}
          editingService={servicioConSena()}
          {...sinImagen()}
        />
      )

      fireEvent.change(montoDeSena(), { target: { value: '150' } })
      expect(screen.getByText('El porcentaje no puede superar 100.')).toBeInTheDocument()

      fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))
      const alerta = await screen.findByRole('alert')
      expect(scrollIntoView).toHaveBeenCalled()
      expect(scrollIntoView.mock.contexts).toContain(alerta)
    } finally {
      delete (Element.prototype as Partial<Element>).scrollIntoView
    }
  })

  // Revision R3: el 422 del servidor (la base o una validacion que el cliente
  // no replica) se mapea por campo, nunca con el texto de Pydantic.
  it('un 422 del servidor en deposit_amount dice que revisar, sin texto crudo', async () => {
    const onSubmit = jest.fn().mockRejectedValue(
      new ValidationError(
        'Value error, deposit_amount: un porcentaje de seña no puede superar 100',
        {
          errorCode: 'VALIDATION_ERROR',
          statusCode: 422,
          detail: ['Value error, deposit_amount: un porcentaje de seña no puede superar 100']
        }
      )
    )
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent('Revisá la seña')
    expect(alerta).not.toHaveTextContent('Value error')
  })

  // Decision de Mateo (2026-10-03): una seña obligatoria necesita con que
  // cobrarse. El 422 DEPOSIT_CHANNEL_REQUIRED dice que configurar, y el
  // formulario lo muestra tal cual (no es un error de un campo).
  it('un 422 DEPOSIT_CHANNEL_REQUIRED dice como habilitar un canal de cobro', async () => {
    const aviso =
      'Para pedir una seña obligatoria, conectá Mercado Pago (con los cobros online activos) o cargá en Configuración un WhatsApp válido del negocio (con código de área). Sin uno de los dos, el cliente no tiene cómo pagarla.'
    const onSubmit = jest
      .fn()
      .mockRejectedValue(
        new ValidationError(aviso, { errorCode: 'DEPOSIT_CHANNEL_REQUIRED', statusCode: 422 })
      )
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    const alerta = await screen.findByRole('alert')
    expect(alerta).toHaveTextContent(aviso)
  })

  it('al editar con datos validos guarda igual', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    const onClose = jest.fn()
    render(
      <ServiceFormModal
        isOpen
        onClose={onClose}
        onSubmit={async (data) => {
          await service.updateService('svc_1', data)
        }}
        editingService={servicioConSena()}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByDisplayValue('Corte premium'), {
      target: { value: 'Renombrado' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(onClose).toHaveBeenCalledTimes(1))
    expect(repo.update).toHaveBeenCalledWith(
      'svc_1',
      expect.objectContaining({ name: 'Renombrado', depositType: 'percent', depositAmount: 50 })
    )
    expect(screen.queryByRole('alert')).not.toBeInTheDocument()
  })
})

/**
 * 2026-09-30: el panel no podia subir la imagen de un servicio aunque el
 * backend ya lo permitia. La subida y la baja se guardan al instante; el riesgo
 * es que el formulario siga con la URL VIEJA y un Guardar posterior la mande:
 * el backend responde 422 o desvincula y borra la imagen recien subida
 * (modules/stores/media.py::resolve_image_link).
 */
describe('ServiceFormModal — imagen del servicio', () => {
  const URL_VIEJA = 'https://app.test/api/stores/media/vieja'
  const URL_NUEVA = 'https://app.test/api/stores/media/nueva'
  const PNG = [0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a, 0, 0, 0, 0]

  const conImagen = (imageUrl: string | null) =>
    Service.fromPrimitives({ ...servicioConSena().toPrimitives(), image_url: imageUrl })

  const montar = (
    opciones: {
      editingService?: Service | null
      onUploadImage?: jest.Mock
      readOnlyReason?: string
    } = {}
  ) => {
    const props = {
      onSubmit: jest.fn().mockResolvedValue(undefined),
      onUploadImage: opciones.onUploadImage ?? jest.fn().mockResolvedValue(conImagen(URL_NUEVA)),
      onRemoveImage: jest.fn().mockResolvedValue(conImagen(null)),
      readOnlyReason: opciones.readOnlyReason
    }
    const editingService =
      'editingService' in opciones ? opciones.editingService : conImagen(URL_VIEJA)
    render(
      <ServiceFormModal isOpen onClose={jest.fn()} editingService={editingService} {...props} />
    )
    return props
  }

  const elegir = (file: File) =>
    fireEvent.change(screen.getByLabelText(/Subir imagen/i), { target: { files: [file] } })

  const urlDelFormulario = () =>
    screen.getByPlaceholderText<HTMLInputElement>('https://.../servicio.jpg').value

  const png = () => new File([new Uint8Array(PNG)], 'foto.png', { type: 'image/png' })

  // 2026-10-02 (F4-15): la vista previa no tenia tamano ni carga diferida y
  // el modal saltaba al llegar la imagen.
  it('la vista previa reserva su caja de 48 px y carga diferida', () => {
    montar()

    const img = screen.getByRole('img', { name: 'Corte premium' })
    expect(img).toHaveAttribute('src', URL_VIEJA)
    expect(img).toHaveAttribute('loading', 'lazy')
    expect(img).toHaveAttribute('decoding', 'async')
    expect(img).toHaveAttribute('width', '48')
    expect(img).toHaveAttribute('height', '48')
  })

  it('en el alta no hay input de archivo y se explica por que', () => {
    montar({ editingService: null })

    expect(screen.queryByLabelText(/Subir imagen/i)).not.toBeInTheDocument()
    expect(screen.getByText(/Guardá el servicio para poder subir una imagen/)).toBeInTheDocument()
    // La URL externa sigue disponible en el alta.
    expect(screen.getByPlaceholderText('https://.../servicio.jpg')).toBeInTheDocument()
  })

  it('en la edicion hay un input de archivo solo para PNG, JPEG y WebP', () => {
    montar()

    const input = screen.getByLabelText(/Subir imagen/i)
    expect(input).toHaveAttribute('type', 'file')
    expect(input).toHaveAttribute('accept', 'image/png,image/jpeg,image/webp')
    expect(screen.getByText(/cerrar sin guardar no la deshace/i)).toBeInTheDocument()
  })

  it('una subida OK actualiza la URL y Guardar no manda la vieja', async () => {
    const props = montar()
    const archivo = png()

    elegir(archivo)

    await waitFor(() => expect(props.onUploadImage).toHaveBeenCalledWith('svc_1', archivo))
    await waitFor(() => expect(urlDelFormulario()).toBe(URL_NUEVA))
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(props.onSubmit).toHaveBeenCalledTimes(1))
    expect(props.onSubmit.mock.calls[0]?.[0]).toMatchObject({ imageUrl: URL_NUEVA })
  })

  it('un SVG se rechaza sin llamar a la API', async () => {
    const props = montar()

    elegir(new File(['<svg/>'], 'x.svg', { type: 'image/svg+xml' }))

    expect(
      await screen.findByText(/PNG, JPEG o WebP/, { selector: '[role="alert"] span' })
    ).toBeInTheDocument()
    expect(props.onUploadImage).not.toHaveBeenCalled()
  })

  it('un archivo con magic bytes falsos se rechaza sin llamar a la API', async () => {
    const props = montar()

    elegir(new File(['no soy un png'], 'x.png', { type: 'image/png' }))

    expect(
      await screen.findByText(/no es una imagen/, { selector: '[role="alert"] span' })
    ).toBeInTheDocument()
    expect(props.onUploadImage).not.toHaveBeenCalled()
  })

  it('un error de la API se muestra y la URL no cambia', async () => {
    const props = montar({ onUploadImage: jest.fn().mockRejectedValue(new Error('boom')) })

    elegir(png())

    expect(await screen.findByText('No se pudo subir la imagen')).toBeInTheDocument()
    expect(props.onUploadImage).toHaveBeenCalledTimes(1)
    expect(urlDelFormulario()).toBe(URL_VIEJA)
  })

  it('"Quitar imagen" la borra y Guardar no manda la vieja', async () => {
    const props = montar()

    fireEvent.click(screen.getByRole('button', { name: /Quitar imagen/i }))

    await waitFor(() => expect(props.onRemoveImage).toHaveBeenCalledWith('svc_1'))
    await waitFor(() => expect(urlDelFormulario()).toBe(''))
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(props.onSubmit).toHaveBeenCalledTimes(1))
    expect(props.onSubmit.mock.calls[0]?.[0]).toMatchObject({ imageUrl: '' })
  })

  // 2026-10-01: con la tienda suspendida cada accion fallaba con 402 en vez de
  // verse deshabilitada (FF-15). POST y DELETE /services/{id}/image y el PATCH
  // del guardado no estan en SUSPENSION_ALLOWED_WRITES.
  it('con la tienda suspendida subir, quitar y guardar quedan deshabilitados', () => {
    montar({ readOnlyReason: 'Tienda suspendida' })

    const input = screen.getByLabelText(/Subir imagen/i)
    expect(input).toBeDisabled()
    expect(input.closest('label')).toHaveAttribute('title', 'Tienda suspendida')
    for (const name of [/Quitar imagen/i, /Guardar/i]) {
      const button = screen.getByRole('button', { name })
      expect(button).toBeDisabled()
      expect(button).toHaveAttribute('title', 'Tienda suspendida')
    }
  })

  it('sin suspension subir, quitar y guardar siguen habilitados', () => {
    montar()

    expect(screen.getByLabelText(/Subir imagen/i)).not.toBeDisabled()
    expect(screen.getByRole('button', { name: /Quitar imagen/i })).not.toBeDisabled()
    expect(screen.getByRole('button', { name: /Guardar/i })).not.toBeDisabled()
  })
})

describe('ServiceFormModal — adicionales', () => {
  const conAdicionales = () =>
    Service.fromPrimitives({
      ...servicioConSena().toPrimitives(),
      id: 'svc_1',
      addons: [
        { id: 'add_1', name: 'Strass', unit_price: 500, max_quantity: 10, position: 0 },
        { id: 'add_2', name: 'Diseño', unit_price: 1500, max_quantity: 2, position: 1 }
      ]
    })
  const repositorio = () =>
    ({
      findAll: jest.fn(),
      findById: jest.fn(),
      create: jest.fn().mockImplementation(async (created: Service) => created),
      update: jest.fn().mockImplementation(async () => conAdicionales()),
      delete: jest.fn(),
      uploadImage: jest.fn(),
      removeImage: jest.fn()
    }) as jest.Mocked<IServiceRepository>

  it('editar solo la descripcion no manda los adicionales', async () => {
    // El backend reemplaza el conjunto cuando llega: mandarlo sin cambios
    // tocaba adicionales que nadie edito.
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.updateService('svc_1', data)
        }}
        editingService={conAdicionales()}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByDisplayValue('Con lavado'), {
      target: { value: 'Con lavado y secado' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(repo.update).toHaveBeenCalledTimes(1))
    const enviado = repo.update.mock.calls[0]?.[1]
    expect(enviado).toMatchObject({ description: 'Con lavado y secado' })
    expect(enviado).not.toHaveProperty('addons')
  })

  it('al editar arranca con los adicionales del servicio y guardar manda el conjunto entero con sus ids', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={conAdicionales()}
        {...sinImagen()}
      />
    )

    expect(screen.getByLabelText<HTMLInputElement>('Nombre del adicional 1').value).toBe('Strass')
    fireEvent.click(screen.getByRole('button', { name: 'Bajar el adicional 1' }))
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0]?.[0]).toMatchObject({
      addons: [
        { id: 'add_2', name: 'Diseño', unitPrice: 1500, maxQuantity: 2 },
        { id: 'add_1', name: 'Strass', unitPrice: 500, maxQuantity: 10 }
      ]
    })
  })

  it('un adicional agregado al editar viaja sin id junto a los existentes', async () => {
    const onSubmit = jest.fn().mockResolvedValue(undefined)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={conAdicionales()}
        {...sinImagen()}
      />
    )

    fireEvent.click(screen.getByRole('button', { name: /Agregar adicional/ }))
    fireEvent.change(screen.getByLabelText('Nombre del adicional 3'), {
      target: { value: 'Esmalte' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    expect(onSubmit.mock.calls[0]?.[0].addons).toEqual([
      expect.objectContaining({ id: 'add_1', name: 'Strass' }),
      expect.objectContaining({ id: 'add_2', name: 'Diseño' }),
      expect.objectContaining({ id: null, name: 'Esmalte' })
    ])
  })

  it('un nombre repetido se rechaza en el cliente con el motivo', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.updateService('svc_1', data)
        }}
        editingService={conAdicionales()}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByLabelText('Nombre del adicional 2'), {
      target: { value: 'strass' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() =>
      expect(screen.getByText(/El adicional "strass" está repetido/)).toBeInTheDocument()
    )
    expect(repo.update).not.toHaveBeenCalled()
  })

  it('un servicio nuevo arranca sin adicionales y se pueden agregar', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.createService(data)
        }}
        {...sinImagen()}
      />
    )

    expect(screen.getByText('Este servicio no tiene adicionales.')).toBeInTheDocument()
    fireEvent.change(screen.getByPlaceholderText('Ej: Corte de Cabello Premium'), {
      target: { value: 'Uñas esculpidas' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Agregar adicional/ }))
    fireEvent.change(screen.getByLabelText('Nombre del adicional 1'), {
      target: { value: 'Strass' }
    })
    fireEvent.change(screen.getByLabelText('Precio por unidad del adicional 1'), {
      target: { value: '500' }
    })
    fireEvent.change(screen.getByLabelText('Cantidad máxima del adicional 1'), {
      target: { value: '10' }
    })
    fireEvent.click(screen.getByRole('button', { name: /Crear Servicio/i }))

    await waitFor(() => expect(repo.create).toHaveBeenCalledTimes(1))
    const creado = repo.create.mock.calls[0]?.[0] as Service
    expect(creado.addons.map((addon) => addon.toPrimitives())).toEqual([
      { id: null, name: 'Strass', unit_price: 500, max_quantity: 10, position: 0 }
    ])
  })
})

describe('ServiceFormModal — diseño previo (S7)', () => {
  const conDiseno = (
    patch: { requires_prior_design?: boolean; prior_design_message?: string | null } = {}
  ) =>
    Service.fromPrimitives({
      ...servicioConSena().toPrimitives(),
      id: 'svc_1',
      requires_prior_design: true,
      prior_design_message: 'Traé tu idea en una foto',
      ...patch
    })
  const repositorio = () =>
    ({
      findAll: jest.fn(),
      findById: jest.fn(),
      create: jest.fn().mockImplementation(async (created: Service) => created),
      update: jest.fn().mockImplementation(async () => conDiseno()),
      delete: jest.fn(),
      uploadImage: jest.fn(),
      removeImage: jest.fn()
    }) as jest.Mocked<IServiceRepository>

  const opcion = () =>
    screen.getByRole<HTMLInputElement>('checkbox', { name: 'Requiere diseño previo' })
  const mensaje = () => screen.getByLabelText<HTMLTextAreaElement>('Mensaje para la clienta')

  const editar = (servicio: Service, onSubmit = jest.fn().mockResolvedValue(undefined)) => {
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={onSubmit}
        editingService={servicio}
        {...sinImagen()}
      />
    )
    return onSubmit
  }

  const enviado = async (onSubmit: jest.Mock) => {
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))
    await waitFor(() => expect(onSubmit).toHaveBeenCalledTimes(1))
    return onSubmit.mock.calls[0]?.[0] as Record<string, unknown>
  }

  it('un servicio nuevo arranca sin la opcion y sin el campo del mensaje', () => {
    render(<ServiceFormModal isOpen onClose={jest.fn()} onSubmit={jest.fn()} {...sinImagen()} />)

    expect(opcion().checked).toBe(false)
    expect(screen.queryByLabelText('Mensaje para la clienta')).not.toBeInTheDocument()
  })

  it('al crear con la opcion y un mensaje los manda recortados', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    render(
      <ServiceFormModal
        isOpen
        onClose={jest.fn()}
        onSubmit={async (data) => {
          await service.createService(data)
        }}
        {...sinImagen()}
      />
    )

    fireEvent.change(screen.getByPlaceholderText('Ej: Corte de Cabello Premium'), {
      target: { value: 'Uñas esculpidas' }
    })
    fireEvent.click(opcion())
    expect(mensaje().getAttribute('placeholder')).toBe(
      'Si lo dejás vacío: Mandale tu diseño a tu negocio por WhatsApp para que lo vea antes del turno.'
    )
    fireEvent.change(mensaje(), { target: { value: '  Mandame una foto de referencia  ' } })
    fireEvent.click(screen.getByRole('button', { name: /Crear Servicio/i }))

    await waitFor(() => expect(repo.create).toHaveBeenCalledTimes(1))
    const creado = repo.create.mock.calls[0]?.[0] as Service
    expect(creado.requiresPriorDesign).toBe(true)
    expect(creado.priorDesignMessage).toBe('Mandame una foto de referencia')
  })

  it('al editar arranca con la opcion y el mensaje guardados, con el contador', () => {
    editar(conDiseno())

    expect(opcion().checked).toBe(true)
    expect(mensaje().value).toBe('Traé tu idea en una foto')
    expect(screen.getByText('24/500')).toHaveAttribute('aria-live', 'polite')
  })

  it('editar el mensaje manda solo el mensaje', async () => {
    const onSubmit = editar(conDiseno())

    fireEvent.change(mensaje(), { target: { value: 'Otra indicación ' } })
    const data = await enviado(onSubmit)

    expect(data.priorDesignMessage).toBe('Otra indicación')
    expect(data).not.toHaveProperty('requiresPriorDesign')
  })

  it('vaciar el mensaje lo borra (null)', async () => {
    const onSubmit = editar(conDiseno())

    fireEvent.change(mensaje(), { target: { value: '   ' } })
    const data = await enviado(onSubmit)

    expect(data.priorDesignMessage).toBeNull()
  })

  it('editar otra cosa no manda ningun campo del diseño previo', async () => {
    const onSubmit = editar(conDiseno())

    fireEvent.change(screen.getByDisplayValue('Con lavado'), { target: { value: 'Con secado' } })
    const data = await enviado(onSubmit)

    expect(data).toMatchObject({ description: 'Con secado' })
    expect(data).not.toHaveProperty('requiresPriorDesign')
    expect(data).not.toHaveProperty('priorDesignMessage')
  })

  it('destildar la opcion la apaga y conserva el mensaje guardado', async () => {
    const onSubmit = editar(conDiseno())

    fireEvent.click(opcion())
    expect(screen.queryByLabelText('Mensaje para la clienta')).not.toBeInTheDocument()
    const data = await enviado(onSubmit)

    expect(data.requiresPriorDesign).toBe(false)
    expect(data).not.toHaveProperty('priorDesignMessage')
  })

  it('un mensaje de 501 caracteres se rechaza con el motivo y no llama a la API', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    editar(
      conDiseno(),
      jest.fn(async (data) => {
        await service.updateService('svc_1', data)
      })
    )

    fireEvent.change(mensaje(), { target: { value: 'a'.repeat(501) } })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    expect(await screen.findByRole('alert')).toHaveTextContent(
      'El mensaje del diseño previo no puede superar los 500 caracteres'
    )
    expect(repo.update).not.toHaveBeenCalled()
  })

  it('500 caracteres con espacios alrededor pasan recortados', async () => {
    const repo = repositorio()
    const service = new ServiceService(repo)
    editar(
      conDiseno(),
      jest.fn(async (data) => {
        await service.updateService('svc_1', data)
      })
    )

    fireEvent.change(mensaje(), { target: { value: `  ${'a'.repeat(500)}  ` } })
    fireEvent.click(screen.getByRole('button', { name: /Guardar/i }))

    await waitFor(() => expect(repo.update).toHaveBeenCalledTimes(1))
    expect(repo.update.mock.calls[0]?.[1]).toMatchObject({ priorDesignMessage: 'a'.repeat(500) })
  })
})
