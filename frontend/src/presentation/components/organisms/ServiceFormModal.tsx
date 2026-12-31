import React, { useState, useEffect, useId } from 'react'

import {
  X,
  Loader2,
  Briefcase,
  Clock,
  Eye,
  Video,
  DollarSign,
  Check,
  Wallet,
  Image as ImageIcon,
  Trash2,
  Upload,
  PenTool
} from 'lucide-react'

import {
  defaultPriorDesignMessage,
  MAX_PRIOR_DESIGN_MESSAGE_LENGTH,
  normalizePriorDesignMessage,
  Service,
  type ServiceDepositMode,
  type ServiceDepositType
} from '@domain/entities/Service'

import {
  getClientValidationMessages,
  MAX_SERVICE_PRICE
} from '@application/validators/service.validators'

import { getErrorMessage } from '@shared/errors/getErrorMessage'
import { formatAmountInput, parseAmountInput } from '@shared/utils/amountInput'
import { validateServiceImage } from '@shared/utils/imageFile'

import { colors2000s, buttonStyles2000s } from '../../../theme/colors'
import { revealOnMount } from '../../lib/revealOnMount'
import { addonsChanged, toAddonFormValues } from '../../lib/serviceAddonsForm'
import { create2000sModalInputStyle, create2000sModalSurfaceStyle } from '../../lib/surfaceStyles'
import type { ServiceFormValues } from '../../types/forms'
import { FormErrorAlert } from '../molecules/FormErrorAlert'
import { ServiceAddonsEditor } from '../molecules/ServiceAddonsEditor'

/**
 * Lo que manda el formulario. Los campos del diseño previo (S7) viajan en el
 * alta y, al editar, solo si cambiaron: como los adicionales, editar otra cosa
 * no los toca.
 */
export type ServiceFormSubmitValues = ServiceFormValues & {
  requiresPriorDesign?: boolean
  priorDesignMessage?: string | null
}

/** Estado del formulario: el mensaje es el texto tal cual se tipea. */
type ServiceFormState = Omit<ServiceFormValues, 'price'> & {
  requiresPriorDesign: boolean
  priorDesignMessage: string
}

interface ServiceFormModalProps {
  isOpen: boolean
  onClose: () => void
  onSubmit: (data: ServiceFormSubmitValues) => Promise<void>
  editingService?: Service | null
  // Subir y quitar la imagen persisten al instante, sin pasar por Guardar.
  onUploadImage: (id: string, file: File) => Promise<Service>
  onRemoveImage: (id: string) => Promise<Service>
  /**
   * Tienda suspendida (FF-15): guardar y la imagen responden 402. Cubre el
   * modal que quedo abierto antes de que cargara el plan.
   */
  readOnlyReason?: string | null
}

const PRICE_RANGE_ERROR = 'El precio tiene que ser de 0 a 10.000.000.'

// Un 422 del servidor nombra el campo; nunca el texto crudo (regla 20).
const SERVICE_FIELD_ERRORS: Partial<Record<string, string>> = {
  deposit_amount:
    'Revisá la seña: un porcentaje va de 1 a 100 y un monto fijo tiene que ser mayor a 0.',
  name: 'El nombre tiene que tener entre 2 y 255 caracteres.',
  description: 'La descripción es demasiado larga o tiene caracteres no permitidos.',
  duration_minutes: 'La duración tiene que ser de 1 a 480 minutos.',
  price: PRICE_RANGE_ERROR,
  addons: 'Revisá los adicionales: hasta 20, con nombre, sin repetir.',
  unit_price: 'El precio de un adicional tiene que ser de 0 a 1.000.000.',
  max_quantity: 'La cantidad máxima de un adicional tiene que ser de 1 a 99.'
}

const PRESET_COLORS = [
  '#3b82f6',
  '#ff8c42',
  '#10b981',
  '#eab308',
  '#8b5cf6',
  '#ec4899',
  '#ef4444',
  '#71717a'
]

const DEPOSIT_MODE_LABELS: ReadonlyArray<{ value: ServiceDepositMode; label: string }> = [
  { value: 'none', label: 'Sin seña' },
  { value: 'optional', label: 'Opcional' },
  { value: 'required', label: 'Obligatoria' }
]

const DEPOSIT_TYPE_LABELS: ReadonlyArray<{ value: ServiceDepositType; label: string }> = [
  { value: 'percent', label: 'Porcentaje' },
  { value: 'fixed', label: 'Monto fijo' },
  { value: 'full', label: 'Total' }
]

const PRIOR_DESIGN_PLACEHOLDER = `Si lo dejás vacío: ${defaultPriorDesignMessage('tu negocio')}`

const EMPTY_FORM: ServiceFormState = {
  name: '',
  description: '',
  durationMinutes: 30,
  color: '#3b82f6',
  imageUrl: '',
  youtubeTrailerUrl: '',
  // Espejo de los defaults del backend: un servicio nuevo nace sin seña.
  depositMode: 'none',
  depositType: 'percent',
  depositAmount: null,
  requiresPriorDesign: false,
  priorDesignMessage: '',
  addons: []
}

export const ServiceFormModal: React.FC<ServiceFormModalProps> = ({
  isOpen,
  onClose,
  onSubmit,
  editingService,
  onUploadImage,
  onRemoveImage,
  readOnlyReason = null
}) => {
  const blockedTitle = readOnlyReason ?? undefined
  const [loading, setLoading] = useState(false)
  const [error, setError] = useState<string | null>(null)
  const [formData, setFormData] = useState<ServiceFormState>(EMPTY_FORM)
  const [priceText, setPriceText] = useState('0')
  const priceId = useId()
  const priceErrorId = `${priceId}-error`
  const [priceError, setPriceError] = useState<string | null>(null)
  const priorDesignHintId = useId()
  const priorDesignCounterId = useId()
  const [imageBusy, setImageBusy] = useState(false)
  const [imageError, setImageError] = useState<string | null>(null)

  useEffect(() => {
    setImageError(null)
    setPriceError(null)
    if (editingService) {
      const p = editingService.toPrimitives()
      setPriceText(String(p.price).replace('.', ','))
      setFormData({
        name: p.name,
        description: p.description || '',
        durationMinutes: p.duration_minutes,
        color: p.color || '#3b82f6',
        imageUrl: p.image_url || '',
        youtubeTrailerUrl: p.youtube_trailer_url || '',
        // Los tres valores REALES del servicio. Si arrancaran en los defaults,
        // guardar el formulario apagaria una seña ya configurada y la tienda
        // dejaria de cobrarla sin que nadie lo pidiera.
        depositMode: p.deposit_mode,
        depositType: p.deposit_type,
        depositAmount: p.deposit_amount,
        requiresPriorDesign: p.requires_prior_design,
        priorDesignMessage: p.prior_design_message ?? '',
        // Los adicionales que tiene, con su id: si la lista cambia se manda
        // entera y el backend actualiza en el lugar los que traen id.
        addons: toAddonFormValues(editingService.addons)
      })
    } else {
      setPriceText('0')
      setFormData(EMPTY_FORM)
    }
  }, [editingService, isOpen])

  if (!isOpen) return null

  // Se calcula en el render, no en un efecto: `full` significa 100% del precio
  // y no lleva monto aparte, y sin seña el monto no significa nada.
  const needsDepositAmount = formData.depositMode !== 'none' && formData.depositType !== 'full'
  // Aviso junto al campo: el motivo del submit sale arriba del formulario y
  // con el modal scrolleado no se veia (QA 2026-10-02).
  const percentTooHigh =
    needsDepositAmount && formData.depositType === 'percent' && (formData.depositAmount ?? 0) > 100
  // El tope del mensaje se cuenta recortado, como lo guarda el backend.
  const priorDesignLength = formData.priorDesignMessage.trim().length
  const priorDesignTooLong = priorDesignLength > MAX_PRIOR_DESIGN_MESSAGE_LENGTH

  const parsedPrice = parseAmountInput(priceText, { allowZero: true })
  const price = parsedPrice.ok && parsedPrice.value <= MAX_SERVICE_PRICE ? parsedPrice.value : null

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault()
    setError(null)
    if (price === null) {
      setPriceError(parsedPrice.ok ? PRICE_RANGE_ERROR : parsedPrice.error)
      return
    }
    setLoading(true)
    try {
      // Sin cambios en los adicionales, la edicion no los manda: editar solo la
      // descripcion no debe tocarlos.
      const { addons, requiresPriorDesign, priorDesignMessage, ...rest } = formData
      const sendAddons = !editingService || addonsChanged(editingService.addons, addons ?? [])
      // Mismo criterio para el diseño previo: el mensaje va recortado (vacio es
      // null) y destildar la opcion no lo borra: el backend lo conserva.
      const message = normalizePriorDesignMessage(priorDesignMessage) ?? null
      const sendRequires =
        !editingService || requiresPriorDesign !== editingService.requiresPriorDesign
      const sendMessage = !editingService || message !== editingService.priorDesignMessage
      await onSubmit({
        ...rest,
        price,
        ...(sendAddons ? { addons } : {}),
        ...(sendRequires ? { requiresPriorDesign } : {}),
        ...(sendMessage ? { priorDesignMessage: message } : {})
      })
      onClose()
    } catch (err) {
      // D-20260930-09: si lo rechazo la validacion del cliente se dice que
      // corregir; "No se pudo guardar" no lo decia. Lo demas sigue por la
      // tabla de codigos (regla 20).
      const motivos = getClientValidationMessages(err)
      setError(
        motivos.length > 0
          ? motivos.join(' · ')
          : getErrorMessage(err, 'No se pudo guardar', {}, SERVICE_FIELD_ERRORS)
      )
    } finally {
      setLoading(false)
    }
  }

  // Con una subida en curso no se cierra: su resultado caeria en el formulario
  // del proximo servicio que se abra.
  const closeIfIdle = () => {
    if (!imageBusy) onClose()
  }

  // Tras subir o quitar, el formulario toma la URL que devolvio el backend. Con
  // la vieja, un Guardar posterior daria 422 (URL de medios de otro id) o
  // desvincularia y borraria la imagen recien subida
  // (modules/stores/media.py::resolve_image_link).
  const runImageChange = async (change: () => Promise<string>, fallback: string) => {
    setImageError(null)
    setImageBusy(true)
    try {
      const imageUrl = await change()
      setFormData((f) => ({ ...f, imageUrl }))
    } catch (err) {
      setImageError(getErrorMessage(err, fallback))
    } finally {
      setImageBusy(false)
    }
  }

  const handleImageUpload = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0]
    event.target.value = '' // permite volver a elegir el mismo archivo
    if (!file || !editingService) return
    // Feedback rapido sin tocar la API; el backend valida igual y manda.
    const invalid = await validateServiceImage(file).catch(() => 'No se pudo leer el archivo.')
    if (invalid) {
      setImageError(invalid)
      return
    }
    await runImageChange(async () => {
      const updated = await onUploadImage(editingService.id, file)
      return updated.imageUrl ?? ''
    }, 'No se pudo subir la imagen')
  }

  const handleImageRemove = async () => {
    if (!editingService) return
    await runImageChange(async () => {
      await onRemoveImage(editingService.id)
      return ''
    }, 'No se pudo quitar la imagen')
  }

  return (
    <div className="fixed inset-0 z-[100] flex items-center justify-center p-4">
      <div className="absolute inset-0 bg-black/45 backdrop-blur-sm" onClick={closeIfIdle} />
      <div
        className="relative w-full max-w-5xl rounded-md duration-200 flex flex-col lg:flex-row overflow-hidden max-h-[95dvh]"
        style={create2000sModalSurfaceStyle()}
      >
        {/* Formulario (Izquierda) */}
        <div className="flex-1 p-8 md:p-10 overflow-y-auto">
          <div className="flex justify-between items-center mb-8">
            <div>
              <h3
                className="text-2xl font-black uppercase tracking-tight text-gray-800"
                style={{ color: colors2000s.text.primary }}
              >
                {editingService ? 'Editar Servicio' : 'Nuevo Servicio'}
              </h3>
              <p
                className="text-xs font-bold text-gray-500"
                style={{ color: colors2000s.text.secondary }}
              >
                Configurá los detalles del servicio.
              </p>
            </div>
            <button
              onClick={closeIfIdle}
              className="w-10 h-10 flex items-center justify-center transition-all active:scale-90"
              style={buttonStyles2000s.default}
            >
              <X size={20} className="text-gray-500" />
            </button>
          </div>

          <form
            onSubmit={(e) => {
              void handleSubmit(e)
            }}
            className="space-y-6"
          >
            <FormErrorAlert message={error} className="mb-4" />
            <div className="space-y-1.5">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1">
                Nombre del Servicio
              </label>
              <input
                value={formData.name}
                onChange={(e) => setFormData({ ...formData, name: e.target.value })}
                className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                style={create2000sModalInputStyle()}
                placeholder="Ej: Corte de Cabello Premium"
                required
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1">
                Descripción
              </label>
              <textarea
                value={formData.description}
                onChange={(e) => setFormData({ ...formData, description: e.target.value })}
                className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all min-h-[100px] resize-none"
                style={create2000sModalInputStyle()}
                placeholder="Describí qué incluye el servicio..."
              />
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1">
                  Duración (min)
                </label>
                <input
                  type="number"
                  value={formData.durationMinutes}
                  onChange={(e) =>
                    setFormData({ ...formData, durationMinutes: parseInt(e.target.value) || 0 })
                  }
                  className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                  style={create2000sModalInputStyle()}
                  min={5}
                  required
                />
              </div>
              <div className="space-y-1.5">
                <label
                  htmlFor={priceId}
                  className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1"
                >
                  Precio ($)
                </label>
                <input
                  id={priceId}
                  type="text"
                  inputMode="decimal"
                  placeholder="7.200,50"
                  value={priceText}
                  onChange={(e) => {
                    setPriceText(e.target.value)
                    setPriceError(null)
                  }}
                  aria-required="true"
                  aria-invalid={priceError !== null}
                  aria-describedby={priceError ? priceErrorId : undefined}
                  className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                  style={create2000sModalInputStyle()}
                />
                {priceError && (
                  <p
                    id={priceErrorId}
                    ref={revealOnMount}
                    role="alert"
                    tabIndex={-1}
                    className="text-[11px] font-bold text-red-600 ml-1 scroll-my-4"
                  >
                    {priceError}
                  </p>
                )}
              </div>
            </div>

            <div className="space-y-4 pt-2">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1 flex items-center gap-2">
                <Wallet size={14} /> Seña
              </label>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
                <div className="space-y-1.5">
                  <label
                    htmlFor="deposit-mode"
                    className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1"
                  >
                    Modo
                  </label>
                  <select
                    id="deposit-mode"
                    value={formData.depositMode}
                    onChange={(e) =>
                      setFormData({
                        ...formData,
                        depositMode: e.target.value as ServiceDepositMode
                      })
                    }
                    className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                    style={create2000sModalInputStyle()}
                  >
                    {DEPOSIT_MODE_LABELS.map((option) => (
                      <option key={option.value} value={option.value}>
                        {option.label}
                      </option>
                    ))}
                  </select>
                  {formData.depositMode === 'required' && (
                    <p className="text-[10px] font-bold text-gray-400 ml-1">
                      Se paga por Mercado Pago o por WhatsApp: necesitás uno de los dos configurado.
                    </p>
                  )}
                </div>

                {formData.depositMode !== 'none' && (
                  <div className="space-y-1.5">
                    <label
                      htmlFor="deposit-type"
                      className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1"
                    >
                      Tipo
                    </label>
                    <select
                      id="deposit-type"
                      value={formData.depositType}
                      onChange={(e) => {
                        const depositType = e.target.value as ServiceDepositType
                        setFormData({
                          ...formData,
                          depositType,
                          // `full` es 100% del precio: no lleva monto aparte.
                          depositAmount: depositType === 'full' ? null : formData.depositAmount
                        })
                      }}
                      className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                      style={create2000sModalInputStyle()}
                    >
                      {DEPOSIT_TYPE_LABELS.map((option) => (
                        <option key={option.value} value={option.value}>
                          {option.label}
                        </option>
                      ))}
                    </select>
                  </div>
                )}
              </div>

              {needsDepositAmount && (
                <div className="space-y-1.5">
                  <label
                    htmlFor="deposit-amount"
                    className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1"
                  >
                    {formData.depositType === 'percent' ? 'Porcentaje (%)' : 'Monto fijo ($)'}
                  </label>
                  <input
                    id="deposit-amount"
                    type="number"
                    value={formData.depositAmount ?? ''}
                    onChange={(e) =>
                      setFormData({
                        ...formData,
                        depositAmount: e.target.value === '' ? null : Number(e.target.value)
                      })
                    }
                    className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                    style={create2000sModalInputStyle()}
                    min={0}
                    // Sin `max` nativo a proposito: el tope del porcentaje (100)
                    // y el monto mayor a 0 los valida el schema del servicio
                    // al crear y al editar (D-20260930-09), con un mensaje que
                    // dice que corregir; la validacion nativa solo frenaba el
                    // submit sin explicar nada. El backend y la base rechazan
                    // lo mismo (`deposit_policy_error`,
                    // `ck_services_deposit_percent_max`).
                    placeholder={formData.depositType === 'percent' ? 'Ej: 30' : 'Ej: 5000'}
                    required
                  />
                  {percentTooHigh && (
                    <p className="text-[11px] font-bold text-red-600 ml-1">
                      El porcentaje no puede superar 100.
                    </p>
                  )}
                  <p className="text-[10px] font-bold text-gray-400 ml-1">
                    {formData.depositType === 'percent'
                      ? 'Porcentaje del precio que el cliente paga para reservar.'
                      : 'Importe fijo que el cliente paga para reservar.'}
                  </p>
                </div>
              )}
            </div>

            <ServiceAddonsEditor
              addons={formData.addons ?? []}
              onChange={(addons) => setFormData({ ...formData, addons })}
            />

            {/* Diseño previo (S7): solo un aviso a la clienta en la pantalla de
                exito, con un boton al WhatsApp de la tienda. El cobro y el
                estado del turno no cambian. */}
            <div className="space-y-3 pt-2">
              <div className="flex items-center gap-3 min-h-[44px]">
                <input
                  id="requires-prior-design"
                  type="checkbox"
                  checked={formData.requiresPriorDesign}
                  onChange={(e) =>
                    setFormData({ ...formData, requiresPriorDesign: e.target.checked })
                  }
                  aria-describedby={priorDesignHintId}
                  className="w-5 h-5 cursor-pointer accent-orange-500"
                />
                <label
                  htmlFor="requires-prior-design"
                  className="flex items-center gap-2 text-[10px] font-black uppercase tracking-widest text-gray-500 cursor-pointer"
                >
                  <PenTool size={14} aria-hidden="true" />
                  Requiere diseño previo
                </label>
              </div>
              <p id={priorDesignHintId} className="text-[10px] font-bold text-gray-400 ml-1">
                Después de reservar, la clienta ve un botón para mandarte su diseño por WhatsApp. El
                pago y la seña no cambian.
              </p>

              {formData.requiresPriorDesign && (
                <div className="space-y-1.5">
                  <label
                    htmlFor="prior-design-message"
                    className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1"
                  >
                    Mensaje para la clienta
                  </label>
                  <textarea
                    id="prior-design-message"
                    value={formData.priorDesignMessage}
                    onChange={(e) =>
                      setFormData({ ...formData, priorDesignMessage: e.target.value })
                    }
                    aria-describedby={priorDesignCounterId}
                    aria-invalid={priorDesignTooLong || undefined}
                    className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all min-h-[80px] resize-none"
                    style={create2000sModalInputStyle()}
                    // Sin `maxLength` nativo: el tope se cuenta recortado y el
                    // motivo lo da el schema del servicio, como la seña.
                    placeholder={PRIOR_DESIGN_PLACEHOLDER}
                  />
                  <p
                    id={priorDesignCounterId}
                    aria-live="polite"
                    className={`text-[10px] font-bold ml-1 ${
                      priorDesignTooLong ? 'text-red-600' : 'text-gray-400'
                    }`}
                  >
                    {priorDesignLength}/{MAX_PRIOR_DESIGN_MESSAGE_LENGTH}
                  </p>
                </div>
              )}
            </div>

            <div className="space-y-1.5">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1 flex items-center gap-2">
                <ImageIcon size={14} /> Imagen del servicio
              </label>
              {editingService ? (
                <div className="flex flex-wrap items-center gap-3">
                  <label
                    className={`inline-flex items-center gap-2 px-4 py-2.5 font-black uppercase tracking-widest text-[11px] transition-all active:scale-95 ${
                      blockedTitle ? 'opacity-50 cursor-not-allowed' : 'cursor-pointer'
                    }`}
                    style={buttonStyles2000s.default}
                    title={blockedTitle}
                  >
                    {imageBusy ? (
                      <Loader2 className="w-4 h-4 animate-spin" />
                    ) : (
                      <Upload className="w-4 h-4" />
                    )}
                    {imageBusy ? 'Guardando...' : 'Subir imagen'}
                    <input
                      type="file"
                      accept="image/png,image/jpeg,image/webp"
                      className="hidden"
                      disabled={imageBusy || readOnlyReason !== null}
                      onChange={(e) => void handleImageUpload(e)}
                    />
                  </label>
                  {formData.imageUrl ? (
                    <button
                      type="button"
                      onClick={() => void handleImageRemove()}
                      disabled={imageBusy || readOnlyReason !== null}
                      title={blockedTitle}
                      className="inline-flex items-center gap-2 px-4 py-2.5 font-black uppercase tracking-widest text-[11px] transition-all active:scale-95 disabled:opacity-50"
                      style={buttonStyles2000s.default}
                    >
                      <Trash2 className="w-4 h-4" /> Quitar imagen
                    </button>
                  ) : null}
                  <p className="w-full text-[10px] font-bold text-gray-400 ml-1">
                    PNG, JPEG o WebP · máx 1 MB. Subir o quitar la imagen se guarda al instante:
                    cerrar sin guardar no la deshace.
                  </p>
                </div>
              ) : (
                <p className="text-[10px] font-bold text-gray-400 ml-1">
                  Guardá el servicio para poder subir una imagen. Mientras tanto podés pegar una
                  URL.
                </p>
              )}
              <FormErrorAlert message={imageError} />
              <input
                value={formData.imageUrl}
                onChange={(e) => setFormData({ ...formData, imageUrl: e.target.value })}
                className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                style={create2000sModalInputStyle()}
                placeholder="https://.../servicio.jpg"
              />
            </div>

            <div className="space-y-1.5">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 ml-1 flex items-center gap-2">
                <Video size={14} /> Video Trailer (YouTube)
              </label>
              <input
                value={formData.youtubeTrailerUrl}
                onChange={(e) => setFormData({ ...formData, youtubeTrailerUrl: e.target.value })}
                className="w-full rounded-xl px-4 py-3 font-bold border text-sm transition-all"
                style={create2000sModalInputStyle()}
                placeholder="https://youtube.com/..."
              />
            </div>

            <div className="pt-2">
              <label className="text-[10px] font-black uppercase tracking-widest text-gray-400 mb-3 block">
                Color Identificador
              </label>
              <div className="flex flex-wrap gap-3">
                {PRESET_COLORS.map((c) => (
                  <button
                    key={c}
                    type="button"
                    onClick={() => setFormData({ ...formData, color: c })}
                    className="w-8 h-8 rounded-full border-2 transition-all hover:scale-110 active:scale-90"
                    style={{
                      backgroundColor: c,
                      borderColor: formData.color === c ? 'white' : 'transparent',
                      boxShadow:
                        formData.color === c
                          ? `0 0 0 2px ${colors2000s.orange.accent}, 0 4px 6px rgba(0,0,0,0.15)`
                          : '0 2px 4px rgba(0,0,0,0.1)'
                    }}
                  />
                ))}
              </div>
            </div>

            <div className="flex gap-4 pt-6">
              <button
                type="button"
                onClick={closeIfIdle}
                className="px-6 py-4 font-black uppercase tracking-widest text-xs transition-all active:scale-95"
                style={buttonStyles2000s.default}
              >
                Cancelar
              </button>
              <button
                type="submit"
                disabled={loading || imageBusy || readOnlyReason !== null}
                title={blockedTitle}
                className="flex-1 font-black py-4 rounded-xl transition-all uppercase tracking-widest text-xs active:scale-95 disabled:opacity-50"
                style={buttonStyles2000s.selected}
              >
                {loading ? (
                  <Loader2 className="w-5 h-5 animate-spin mx-auto" />
                ) : editingService ? (
                  'Guardar Cambios'
                ) : (
                  'Crear Servicio'
                )}
              </button>
            </div>
          </form>
        </div>

        {/* Vista Previa (Derecha) - metallic brushed preview frame */}
        <div
          className="hidden lg:flex w-[380px] p-10 flex-col justify-start"
          style={{
            background: `linear-gradient(180deg, ${colors2000s.bg.disabled} 0%, ${colors2000s.bg.button} 100%)`,
            boxShadow: 'inset 5px 0 10px rgba(0,0,0,0.02)'
          }}
        >
          <div className="mb-10">
            <h4
              className="font-black flex items-center gap-2 uppercase tracking-tighter text-gray-800"
              style={{ color: colors2000s.text.primary }}
            >
              <Eye size={18} className="text-orange-500" />
              Vista Previa
            </h4>
            <p className="text-[10px] font-black uppercase tracking-widest mt-1 text-gray-400">
              Así se verá en el panel
            </p>
          </div>

          {/* Mirroring ServiceCard.tsx skeuomorphic layout exactly */}
          <div
            className="w-full rounded-md p-6 border-l-[6px] flex flex-col justify-between h-[280px]"
            style={{
              background: `linear-gradient(180deg, ${colors2000s.bg.button} 0%, ${colors2000s.bg.buttonBottom} 100%)`,
              borderTop: `1px solid ${colors2000s.border.default}`,
              borderRight: `1px solid ${colors2000s.border.default}`,
              borderBottom: `1px solid ${colors2000s.border.default}`,
              borderLeftColor: formData.color,
              boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outerMedium}`
            }}
          >
            {/* Top right status badge */}
            <div className="self-end mb-2">
              <span
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded text-[9px] font-black uppercase tracking-widest"
                style={{
                  background: 'white',
                  boxShadow: colors2000s.shadows.insetDark,
                  color: '#10b981'
                }}
              >
                <Check size={12} className="text-emerald-500" />
                ACTIVO
              </span>
            </div>

            <div className="space-y-4 flex-1">
              {/* Header Section: Avatar initials + Titles */}
              <div className="flex items-center gap-4">
                <div
                  className="w-12 h-12 rounded-md text-white flex items-center justify-center flex-shrink-0 shadow-md overflow-hidden"
                  style={{
                    background: `linear-gradient(180deg, ${formData.color} 0%, ${formData.color}dd 100%)`,
                    boxShadow: `${colors2000s.shadows.insetLight}, ${colors2000s.shadows.outer}`
                  }}
                >
                  {formData.imageUrl ? (
                    <img
                      src={formData.imageUrl}
                      alt={formData.name || 'Servicio'}
                      loading="lazy"
                      decoding="async"
                      width={48}
                      height={48}
                      className="w-full h-full object-cover"
                    />
                  ) : (
                    <Briefcase size={22} className="text-white" />
                  )}
                </div>
                <div className="min-w-0 flex-1">
                  <h3 className="font-black text-gray-800 text-sm uppercase tracking-tight truncate leading-tight">
                    {formData.name || 'Nombre del Servicio'}
                  </h3>
                  <p className="text-[10px] font-bold text-gray-400 mt-1 truncate leading-tight">
                    {formData.description || 'La descripción aparecerá aquí...'}
                  </p>
                </div>
              </div>

              {/* Specs metadata rows */}
              <div className="grid grid-cols-2 gap-4 pt-4">
                {/* Duración */}
                <div
                  className="p-2.5 rounded-md flex items-center gap-2"
                  style={{
                    background: 'white',
                    boxShadow: colors2000s.shadows.insetDark
                  }}
                >
                  <Clock size={14} className="text-gray-400" />
                  <div>
                    <p className="text-[7px] font-black text-gray-400 uppercase tracking-widest leading-none mb-0.5">
                      Duración
                    </p>
                    <p className="text-[10px] font-black text-gray-800 leading-none">
                      {formData.durationMinutes} min
                    </p>
                  </div>
                </div>

                {/* Precio */}
                <div
                  className="p-2.5 rounded-md flex items-center gap-2"
                  style={{
                    background: 'white',
                    boxShadow: colors2000s.shadows.insetDark
                  }}
                >
                  <DollarSign size={14} className="text-orange-500" />
                  <div>
                    <p className="text-[7px] font-black text-gray-400 uppercase tracking-widest leading-none mb-0.5">
                      Precio
                    </p>
                    <p
                      className="text-[10px] font-black leading-none"
                      style={{ color: formData.color }}
                    >
                      {price === null ? '—' : `$ ${formatAmountInput(price)}`}
                    </p>
                  </div>
                </div>
              </div>
            </div>
          </div>
        </div>
      </div>
    </div>
  )
}
