import { BaseService } from './BaseService'
import { User, type UserWriteInput } from '../../domain/entities/User'
import type { IUserRepository, UserListQuery } from '../../domain/repositories/IUserRepository'
import { CreateUserUseCase } from '../../domain/use-cases/user/CreateUserUseCase'
import type { CreateUserInput } from '../../domain/use-cases/user/CreateUserUseCase'
import { UserRole } from '../../domain/value-objects/UserRole'
import apiClient from '../../infrastructure/http/client'
import { HttpUserRepository } from '../../infrastructure/repositories/HttpUserRepository'
import { clientPhoneDigits, clientPhoneSearchTerm } from '../../shared/utils/clientPhone'
import { displayableEmail } from '../../shared/utils/deliverableEmail'
import {
  matchClientPhone,
  storedPhoneDigits,
  type ClientPhoneMatch
} from '../../shared/utils/panelPhone'
import { createUserSchema } from '../validators/user.validators'

/** Lo minimo de una ficha para elegirla al cargar un turno. */
export interface ClientCandidate {
  id: string
  /** null si la ficha no tiene nombre ni apellido. */
  name: string | null
  phone: string
  /** Solo una casilla real; el email tecnico (`.noreply`) sale como null. */
  email: string | null
  isActive: boolean
  /**
   * `same`: el alta usa esta ficha aunque no se la elija, asi que no se puede
   * cargar como otro cliente. Los demas son sugerencias.
   */
  match: ClientPhoneMatch
  /** Lo que viaja al elegirla; null si el alta la rechaza (ver `storedPhoneDigits`). */
  phoneDigits: string | null
}

export interface ClientPhoneMatches {
  candidates: ClientCandidate[]
  /** El servidor lleno la pagina: puede haber mas coincidencias sin mostrar. */
  truncated: boolean
  /** Ni preguntando por el numero entero se sabe si falta una ficha `same`. */
  sameUnresolved: boolean
}

const CLIENT_PHONE_SEARCH_LIMIT = 50

/**
 * Service to manage User operations.
 * Extends BaseService<User> to leverage template execute method, logging, and error handling.
 */
export class UserService extends BaseService<User> {
  protected repository: IUserRepository
  private createUserUseCase: CreateUserUseCase

  /**
   * Initializes a new instance of the UserService.
   *
   * @param userRepository The injected User repository implementation.
   */
  constructor(userRepository: IUserRepository) {
    super()
    this.repository = userRepository
    this.createUserUseCase = new CreateUserUseCase(userRepository)
  }

  /**
   * Creates a new user in the system after validating inputs.
   *
   * @param input Raw user registration input.
   * @returns A promise that resolves to the created User entity.
   */
  async createUser(input: CreateUserInput): Promise<User> {
    return await this.execute(async () => {
      // El schema valida en snake_case; el llamador (UserManagementContainer)
      // ya mapea el formulario a CreateUserInput, sin cast en el medio.
      const validatorInput = {
        ...input,
        first_name: input.firstName,
        last_name: input.lastName
      }

      const validated = this.validate(validatorInput, createUserSchema)

      return await this.createUserUseCase.execute({
        ...validated,
        firstName: validated.first_name,
        lastName: validated.last_name
      })
    }, 'createUser')
  }

  /**
   * Searches the store's users on the server (name/phone `q`, exact `email`,
   * capped by `limit`).
   *
   * @param query Search filters; see `UserListQuery`.
   * @param signal Cancels the request (react-query passes its own).
   * @returns A promise that resolves to at most `query.limit` users.
   */
  async listUsers(query: UserListQuery, signal?: AbortSignal): Promise<User[]> {
    return await this.execute(() => this.repository.list(query, signal), 'listUsers')
  }

  /**
   * Finds the store's clients whose phone matches what the user typed, the
   * same phone first. Inactive clients are included: booking with their phone
   * uses their record. Only store admins may call it (403 for the rest).
   *
   * @param phone Phone as typed, in any format.
   * @param signal Cancels the request (react-query passes its own).
   */
  async findClientsByPhone(phone: string, signal?: AbortSignal): Promise<ClientPhoneMatches> {
    const search = (q: string) =>
      this.listUsers(
        { q, role: 'client', limit: CLIENT_PHONE_SEARCH_LIMIT, includeInactive: true },
        signal
      )
    const isFull = (page: User[]) => page.length >= CLIENT_PHONE_SEARCH_LIMIT
    const term = clientPhoneSearchTerm(phone)
    const digits = clientPhoneDigits(phone)
    const page = await search(term)
    // Con la pagina llena, la ficha de ese mismo telefono pudo quedar afuera y
    // el alta la usaria igual. Con el numero entero el servidor devuelve todas
    // las formas de ese telefono (`panel_phone_forms`), las que mira el alta.
    const exact = isFull(page) && digits !== term ? await search(digits) : page
    const users = [...new Map([...exact, ...page].map((user) => [user.id, user])).values()]
    const candidates = users.flatMap((user): ClientCandidate[] => {
      const match = user.phone ? matchClientPhone(phone, user.phone) : null
      if (!user.phone || !match) return []
      const email = user.email.getValue()
      return [
        {
          id: user.id,
          name: [user.firstName, user.lastName].filter(Boolean).join(' ') || null,
          phone: user.phone,
          email: displayableEmail(email),
          isActive: user.isActive,
          match,
          phoneDigits: storedPhoneDigits(user.phone)
        }
      ]
    })
    return {
      candidates: (['same', 'likely', 'partial'] as const).flatMap((match) =>
        candidates.filter((candidate) => candidate.match === match)
      ),
      truncated: isFull(page),
      sameUnresolved: isFull(exact)
    }
  }

  /**
   * Lists the store's active clients (GET /users/?role=client; the backend
   * leaves out inactive users by default).
   */
  async listClients(): Promise<User[]> {
    return await this.execute(
      () => this.repository.findByRole(UserRole.create('client')),
      'listClients'
    )
  }

  /**
   * Deactivates a user (DELETE /users/{id} is a soft delete on the backend:
   * the row stays, `is_active` goes false and the sessions are revoked).
   *
   * @param id The unique identifier of the user to deactivate.
   * @returns A promise resolving to void.
   */
  async deleteUser(id: string): Promise<void> {
    await this.execute(async () => {
      await this.repository.delete(id)
    }, 'deleteUser')
  }

  /**
   * Updates partial data of a user.
   *
   * @param id The unique identifier of the user to update.
   * @param data The fields to write; only the ones present are sent.
   * @returns A promise that resolves to the updated User entity.
   */
  async updateUser(id: string, data: UserWriteInput): Promise<User> {
    return await this.execute(async () => {
      return await this.repository.update(id, data)
    }, 'updateUser')
  }
}

export const userService = new UserService(new HttpUserRepository(apiClient))
