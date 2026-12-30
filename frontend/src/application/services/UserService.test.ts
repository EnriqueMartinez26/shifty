// El singleton `userService` exportado por UserService.ts importa el
// apiClient real (que a su vez toca runtime-env.ts / import.meta, que
// ts-jest no compila fuera de node_modules). Se mockea el módulo del
// cliente HTTP para poder cargar la clase bajo test sin arrastrar esa cadena.
jest.mock('../../infrastructure/http/client', () => ({
  __esModule: true,
  default: {}
}))

import { UserService } from './UserService'
import { User } from '../../domain/entities/User'
import type { IUserRepository } from '../../domain/repositories/IUserRepository'
import type { CreateUserInput } from '../../domain/use-cases/user/CreateUserUseCase'
import { InMemoryUserRepository } from '../../infrastructure/repositories/InMemoryUserRepository'

describe('UserService', () => {
  let mockRepository: jest.Mocked<IUserRepository>
  let service: UserService

  beforeEach(() => {
    mockRepository = {
      create: jest.fn(),
      findAll: jest.fn(),
      findById: jest.fn(),
      update: jest.fn(),
      delete: jest.fn(),
      findByEmail: jest.fn(),
      findByRole: jest.fn(),
      list: jest.fn()
    } as unknown as jest.Mocked<IUserRepository>

    service = new UserService(mockRepository)
  })

  describe('createUser', () => {
    it('should successfully validate input, trigger CreateUserUseCase, and create a user', async () => {
      const input: CreateUserInput = {
        email: 'test@example.com',
        password: 'securePassword123',
        firstName: 'John',
        lastName: 'Doe',
        phone: '123456789',
        role: 'client'
      }

      const expectedUser = User.fromPrimitives({
        id: 'user-id-123',
        email: input.email,
        firstName: input.firstName ?? null,
        lastName: input.lastName ?? null,
        phone: input.phone ?? null,
        role: input.role,
        isActive: true,
        createdAt: new Date().toISOString()
      })

      mockRepository.create.mockResolvedValue(expectedUser)

      const result = await service.createUser(input)

      expect(result).toBe(expectedUser)
      expect(mockRepository.create).toHaveBeenCalledTimes(1)
      expect(mockRepository.create).toHaveBeenCalledWith(expect.any(User), input.password)
    })

    it('el nombre y apellido llegan al usuario creado (bug real del panel)', async () => {
      // El panel mandaba el formulario snake_case y el nombre se pisaba con
      // undefined; ahora UserManagementContainer mapea a CreateUserInput y el
      // servicio no adivina convenciones.
      const input: CreateUserInput = {
        email: 'panel@example.com',
        password: 'securePassword123',
        firstName: 'Ana',
        lastName: 'Gómez',
        phone: '123456789',
        role: 'receptionist'
      }

      mockRepository.create.mockImplementation(async (user) => user as User)

      await service.createUser(input)

      const createdUser = mockRepository.create.mock.calls[0]![0] as User
      expect(createdUser.firstName).toBe('Ana')
      expect(createdUser.lastName).toBe('Gómez')
    })

    // 2026-10-01, D-20261001-01: el piso era 12 (abcdefgh123 = 11 era rechazada);
    // ahora son 6, con tope de 64 caracteres y 72 bytes.
    it('rechaza una contraseña de menos de 6 caracteres, el mismo piso que el backend', async () => {
      const input: CreateUserInput = {
        email: 'test@example.com',
        password: 'abcd1',
        role: 'client'
      }

      await expect(service.createUser(input)).rejects.toThrow(
        'Error de validación: Verifique los datos ingresados.'
      )
      expect(mockRepository.create).not.toHaveBeenCalled()
    })

    it('rechaza una contraseña de más de 72 bytes aunque tenga menos de 64 caracteres', async () => {
      const input: CreateUserInput = {
        email: 'test@example.com',
        password: `${'é'.repeat(36)}12`,
        role: 'client'
      }

      await expect(service.createUser(input)).rejects.toThrow(
        'Error de validación: Verifique los datos ingresados.'
      )
      expect(mockRepository.create).not.toHaveBeenCalled()
    })

    it('should throw validation error when email is invalid', async () => {
      const input = {
        email: 'invalid-email',
        password: '123',
        firstName: 'John',
        lastName: 'Doe',
        role: 'client'
      }

      await expect(service.createUser(input as unknown as CreateUserInput)).rejects.toThrow(
        'Error de validación: Verifique los datos ingresados.'
      )
      expect(mockRepository.create).not.toHaveBeenCalled()
    })
  })

  describe('listUsers', () => {
    it('delega la busqueda al repositorio con el query tal cual', async () => {
      const users = [
        User.fromPrimitives({
          id: '1',
          email: 'user1@example.com',
          firstName: 'U1',
          lastName: 'L1',
          phone: '',
          role: 'client',
          isActive: true,
          createdAt: new Date().toISOString()
        })
      ]
      mockRepository.list.mockResolvedValue(users)
      const query = { q: 'ana', limit: 200, includeInactive: true }

      const result = await service.listUsers(query)

      expect(result).toEqual(users)
      expect(mockRepository.list).toHaveBeenCalledWith(query, undefined)
    })

    it('pasa la senal de cancelacion al repositorio', async () => {
      // 2026-10-02: la senal de react-query no llegaba al repositorio.
      mockRepository.list.mockResolvedValue([])
      const controller = new AbortController()
      const query = { limit: 100 }

      await service.listUsers(query, controller.signal)

      expect(mockRepository.list).toHaveBeenCalledWith(query, controller.signal)
    })
  })

  describe('findClientsByPhone', () => {
    const client = (id: string, phone: string | null, extra: { email?: string } = {}) =>
      User.fromPrimitives({
        id,
        email: extra.email ?? `${id}@example.com`,
        firstName: 'Ana',
        lastName: null,
        phone,
        role: 'client',
        isActive: true,
        createdAt: new Date().toISOString()
      })

    it('pide solo clientes, por el final del telefono, y reenvia la senal', async () => {
      mockRepository.list.mockResolvedValue([])
      const { signal } = new AbortController()

      const result = await service.findClientsByPhone('+54 9 11 5555-0001', signal)

      expect(mockRepository.list).toHaveBeenCalledWith(
        { q: '550001', role: 'client', limit: 50, includeInactive: true },
        signal
      )
      expect(result).toEqual({ candidates: [], truncated: false, sameUnresolved: false })
    })

    it('devuelve lo minimo, el mismo telefono primero, y nunca el email tecnico', async () => {
      mockRepository.list.mockResolvedValue([
        client('otra-area', '5493415550001'),
        client('ilegible', '15155550001'),
        client('misma', '5491155550001', { email: '5491155550001@store1.noreply' }),
        client('con-simbolos', '+54 9 11 5555-0001')
      ])

      const { candidates } = await service.findClientsByPhone('11 5555-0001')

      expect(candidates.map(({ id, match }) => [id, match])).toEqual([
        ['misma', 'likely'],
        ['con-simbolos', 'likely'],
        ['ilegible', 'partial']
      ])
      expect(candidates[0]).toEqual({
        id: 'misma',
        name: 'Ana',
        phone: '5491155550001',
        email: null,
        isActive: true,
        match: 'likely',
        phoneDigits: '5491155550001'
      })

      const nacional = await service.findClientsByPhone('011 15 5555-0001')
      expect(nacional.candidates.map(({ id, match }) => [id, match])).toEqual([
        ['misma', 'same'],
        ['con-simbolos', 'same'],
        ['ilegible', 'partial']
      ])
    })

    it('una pagina llena se informa como recortada', async () => {
      mockRepository.list.mockResolvedValue(
        Array.from({ length: 50 }, (_, i) => client(`c-${i}`, '5493415550001'))
      )

      expect((await service.findClientsByPhone('1155550001')).truncated).toBe(true)
    })

    describe('una pagina llena no prueba que el telefono sea nuevo (2026-12-30)', () => {
      const pagina = Array.from({ length: 50 }, (_, i) => client(`c-${i}`, '5493415550001'))

      it('pregunta por el numero entero y encuentra la ficha que quedo afuera', async () => {
        mockRepository.list.mockImplementation(({ q }: { q?: string }) =>
          Promise.resolve(q === '550001' ? pagina : [client('oculta', '0111555550001')])
        )
        const { signal } = new AbortController()

        const result = await service.findClientsByPhone('+54 9 11 5555-0001', signal)

        expect(mockRepository.list).toHaveBeenLastCalledWith(
          { q: '5491155550001', role: 'client', limit: 50, includeInactive: true },
          signal
        )
        expect(result.candidates[0]).toMatchObject({ id: 'oculta', match: 'same' })
        expect(result).toMatchObject({ truncated: true, sameUnresolved: false })
      })

      it('si el numero entero tambien llena la pagina, queda sin resolver', async () => {
        mockRepository.list.mockResolvedValue(pagina)

        expect(await service.findClientsByPhone('5550001')).toMatchObject({ sameUnresolved: true })
        expect(await service.findClientsByPhone('550001')).toMatchObject({ sameUnresolved: true })
      })

      it('con la lista completa no pregunta dos veces', async () => {
        mockRepository.list.mockResolvedValue(pagina.slice(1))

        expect(await service.findClientsByPhone('1155550001')).toMatchObject({
          sameUnresolved: false
        })
        expect(mockRepository.list).toHaveBeenCalledTimes(1)
      })
    })
  })

  describe('deleteUser', () => {
    it('should call repository delete with correct id', async () => {
      mockRepository.delete.mockResolvedValue(undefined)

      await service.deleteUser('user-id')

      expect(mockRepository.delete).toHaveBeenCalledWith('user-id')
    })
  })

  describe('updateUser', () => {
    it('should call repository update with correct arguments', async () => {
      const updatedUser = User.fromPrimitives({
        id: 'user-id',
        email: 'updated@example.com',
        firstName: 'John',
        lastName: 'Doe',
        phone: '',
        role: 'client',
        isActive: true,
        createdAt: new Date().toISOString()
      })

      mockRepository.update.mockResolvedValue(updatedUser)

      const result = await service.updateUser('user-id', { firstName: 'John' })

      expect(result).toBe(updatedUser)
      expect(mockRepository.update).toHaveBeenCalledWith('user-id', {
        firstName: 'John'
      })
    })
  })

  describe('listClients', () => {
    it('pide los usuarios con rol client al repositorio', async () => {
      const repository = new InMemoryUserRepository()
      const clientUser = User.fromPrimitives({
        id: 'cli-1',
        email: 'ana@example.com',
        firstName: 'Ana',
        lastName: null,
        phone: null,
        role: 'client',
        isActive: true,
        createdAt: '2026-09-01T12:00:00+00:00'
      })
      const staffUser = User.fromPrimitives({
        id: 'stf-1',
        email: 'staff@example.com',
        firstName: 'Beto',
        lastName: null,
        phone: null,
        role: 'staff',
        isActive: true,
        createdAt: '2026-09-01T12:00:00+00:00'
      })
      await repository.create(clientUser)
      await repository.create(staffUser)

      const clients = await new UserService(repository).listClients()

      expect(clients.map((user) => user.id)).toEqual(['cli-1'])
    })
  })
})
