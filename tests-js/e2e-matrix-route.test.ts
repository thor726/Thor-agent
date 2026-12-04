import { execFileSync } from 'node:child_process'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

import { expect, test } from 'vitest'

const script: string = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../scripts/sandbox/generate-e2e-matrix.mjs')
const TAGS: string = JSON.stringify([{ ref: 'v2026.6.19', desktop: true }])

interface Leg {
  name: string
}
type Matrices = Record<'linux' | 'windows' | 'macos', { include: Leg[] }>

function generate(route: string, excludeOs?: string): Matrices {
  const args: string[] = [script, '--tags', TAGS, '--route', route]

  if (excludeOs !== undefined) {
    args.push('--exclude-os', excludeOs)
  }

  return JSON.parse(execFileSync(process.execPath, args, { encoding: 'utf8' })) as Matrices
}

function legNames(matrices: Matrices): string[] {
  return Object.values(matrices).flatMap(m => m.include.map(leg => leg.name))
}

test('a leg name, or the job name GitHub shows for it, runs exactly that leg', () => {
  const leg: Leg | undefined = generate('all').windows.include.find(l =>
    l.name.includes('installer-script+desktop -> desktop-installer@latest')
  )

  expect(leg).toBeDefined()
  expect(legNames(generate(leg!.name))).toEqual([leg!.name])
  expect(legNames(generate(`${leg!.name} / e2e`))).toEqual([leg!.name])
})

test('an OS preset runs that OS whole and no other', () => {
  const all: Matrices = generate('all')
  const windows: Matrices = generate('windows-desktop')

  expect(legNames(windows)).toEqual(all.windows.include.map(l => l.name))
  expect(windows.linux.include).toEqual([])
  expect(windows.macos.include).toEqual([])
})

test('excluding an OS drops exactly that OS matrix (rc.14: --without windows)', () => {
  const all: Matrices = generate('all')
  const noWindows: Matrices = generate('all', 'windows')

  expect(noWindows.windows.include).toEqual([])
  expect(noWindows.linux.include).toEqual(all.linux.include)
  expect(noWindows.macos.include).toEqual(all.macos.include)
})

test('excluding an OS composes with a route preset', () => {
  const windows: Matrices = generate('windows-desktop', 'windows')

  expect(windows.windows.include).toEqual([])
  expect(windows.linux.include).toEqual([])
  expect(windows.macos.include).toEqual([])
})

test('excluding an unknown OS fails instead of silently narrowing the matrix', () => {
  expect(() => generate('all', 'bogus')).toThrow('--exclude-os names unknown OS(s): bogus')
})

test('a route that selects nothing fails instead of running an empty green matrix', () => {
  expect(() => generate('windows: no-such-method')).toThrow()
})

test('the pr route runs one script install updated by thor update per OS start, nothing else', () => {
  const pr: Matrices = generate('pr')

  expect(legNames(pr).sort()).toEqual([
    'linux: installer-script -> thor-update (HEAD -> NEXT)',
    'linux: installer-script -> thor-update (v2026.6.19 -> HEAD)',
    'macos: installer-script -> thor-update (v2026.6.19 -> HEAD)',
    'windows: installer-script -> thor-update (HEAD -> NEXT)',
  ])
})
