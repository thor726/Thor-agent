/**
 * Every gateway's default profile has a door in the portal sidebar's agent
 * list. The redesign lists each gateway's agents as their own groups, the
 * default included, on both sides of a switch: the active gateway's default
 * is marked current, and the at-rest gateway's default stays reachable by
 * pointer. (The classic shell's condensed fleet menu is the same door in
 * another shape; this spec drives the shell that ships by default.)
 *
 * Real app, real local backend, real second thor serve registered as a
 * remote connection; checked from both sides of a switch.
 */

import * as fs from 'node:fs'
import * as path from 'node:path'

import { expect, type Page, test } from '@playwright/test'

import { coreAppEnv, createCoreSandbox, launchCoreApp, waitForInteractive, writeProviderHome } from './harness'
import { startScriptedProvider } from './provider'
import { startRemoteBackend } from './remote-helpers'

const REMOTE_ID = 'linuxhost'
const REMOTE_LABEL = 'Linux host'
// 13 local profiles + the remote's default square already crosses the
// condensed threshold (13) before the roster enumerates the remote's others.
const LOCAL_NAMED = Array.from({ length: 12 }, (_, i) => `local${i + 1}`)
const REMOTE_NAMED = ['inbox', 'research']

function seedProfiles(thorHome: string, names: string[]): void {
  for (const name of names) {
    fs.mkdirSync(path.join(thorHome, 'profiles', name), { recursive: true })
    fs.writeFileSync(path.join(thorHome, 'profiles', name, 'config.yaml'), '')
  }
}

function writeConnectionsRegistry(userDataDir: string, url: string, token: string): void {
  fs.writeFileSync(
    path.join(userDataDir, 'connections.json'),
    JSON.stringify({
      version: 2,
      primary: 'local',
      launchMode: 'primary',
      lastUsed: 'local',
      connections: [
        { id: 'local', kind: 'local', label: 'This device' },
        {
          id: REMOTE_ID,
          kind: 'remote',
          label: REMOTE_LABEL,
          url,
          authMode: 'token',
          token: { encoding: 'plain', value: token }
        }
      ]
    }),
    { encoding: 'utf8', mode: 0o600 }
  )
}

// The default profile's agent group, named for its gateway: the active one
// carries aria-current, the at-rest one is a plain group with its own row.
const defaultGroup = (page: Page, gateway: string) =>
  page.getByRole('group', { name: 'Thor · ' + gateway, exact: true })

const agentGroup = (page: Page, label: string, gateway: string) =>
  page.getByRole('group', { name: label + ' · ' + gateway, exact: true })

async function expectActiveDefault(page: Page, gateway: string, where: string) {
  const group = defaultGroup(page, gateway)
  await expect(group, where + ': the active gateway default has a group').toBeVisible({ timeout: 90_000 })
  await expect(group, where + ': the active gateway default is current').toHaveAttribute('aria-current', 'true')
}

test("the agent list lists the active gateway's default on both sides of a switch (#131632)", async () => {
  test.setTimeout(240_000)
  const provider = await startScriptedProvider()
  const clientBox = createCoreSandbox('fleet-default-client')
  const remoteBox = createCoreSandbox('fleet-default-remote')
  writeProviderHome(clientBox.thorHome, provider.url)
  writeProviderHome(remoteBox.thorHome, provider.url)
  seedProfiles(clientBox.thorHome, LOCAL_NAMED)
  seedProfiles(remoteBox.thorHome, REMOTE_NAMED)
  const remote = await startRemoteBackend(remoteBox)
  writeConnectionsRegistry(clientBox.userDataDir, remote.url, remote.token)

  const { app, page } = await launchCoreApp(coreAppEnv(clientBox))

  try {
    await waitForInteractive(app, page)

    await test.step('on This device: its default is listed beside the remote one', async () => {
      await expectActiveDefault(page, 'This device', 'This device active')
      await expect(agentGroup(page, LOCAL_NAMED[0]!, 'This device')).toBeVisible()
      const remoteDefault = defaultGroup(page, REMOTE_LABEL)
      await expect(remoteDefault, 'the at-rest remote lists its default').toBeVisible({ timeout: 90_000 })
      await expect(remoteDefault).not.toHaveAttribute('aria-current', 'true')
      await remoteDefault.getByRole('button', { name: /^Thor/ }).first().click()
    })

    await test.step('on ' + REMOTE_LABEL + ': its default is listed beside This device', async () => {
      await expect
        .poll(async () => defaultGroup(page, REMOTE_LABEL).getAttribute('aria-current'), {
          message: 'the window re-homed onto ' + REMOTE_LABEL,
          timeout: 120_000,
          intervals: [1_000, 2_000]
        })
        .toBe('true')
      await expectActiveDefault(page, REMOTE_LABEL, REMOTE_LABEL + ' active')
      await expect(agentGroup(page, REMOTE_NAMED[0]!, REMOTE_LABEL)).toBeVisible()
      await expect(defaultGroup(page, 'This device'), 'This device at rest').toBeVisible()
      await expect(defaultGroup(page, 'This device')).not.toHaveAttribute('aria-current', 'true')
    })
  } finally {
    await app.close().catch(() => undefined)
    await remote.kill()
    await provider.close()
    clientBox.cleanup()
    remoteBox.cleanup()
  }
})
