/**
 * The contract probe: one contribution in every SDK area, so the integration
 * suite can mount each area's consumer in both shells and both interface
 * modes and pin where a plugin surface lands. Every render carries a
 * `probe-<area>` test id; data payloads are the smallest honest shape each
 * area's contract accepts.
 */
import { jsx } from 'react/jsx-runtime'

const marker = area => jsx('span', { 'data-testid': `probe-${area}`, children: area })
const renderArea = area => ({ id: area, area, render: () => marker(area) })
const dataRenderArea = area => ({ id: area, area, data: { render: () => marker(area) } })

export default {
  id: 'contract-probe',
  name: 'Contract probe',
  description: 'One contribution in every SDK area, for the contract suite.',
  register(ctx) {
    ctx.i18n.register(
      { en: { title: 'Contract probe' } },
      { redesign: { en: { title: 'Contract probe (redesign)' } } }
    )

    ctx.registerMany([
      // Five panes: the suite pins the count, so a shell change that drops a
      // placement role shows up as a missing pane.
      ...['left', 'right', 'bottom', 'center', 'floating'].map(zone => ({
        id: `pane-${zone}`,
        area: 'panes',
        title: `Probe ${zone}`,
        data: { dock: { zone } },
        render: () => marker(`panes.${zone}`)
      })),
      {
        id: 'page',
        area: 'routes',
        data: { path: '/contract-probe' },
        render: () => marker('routes')
      },
      {
        id: 'page',
        area: 'sidebar.nav',
        data: { codicon: 'beaker', label: 'Probe page', path: '/contract-probe' }
      },
      {
        id: 'prefs',
        area: 'sidebarNav.prefs',
        data: { order: ['contract-probe:page'] }
      },
      dataRenderArea('sessionRow.leading'),
      dataRenderArea('sessionRow.trailing'),
      dataRenderArea('sidebar.profileGroup.header'),
      renderArea('statusBar.left'),
      renderArea('statusBar.right'),
      renderArea('titleBar.left'),
      renderArea('titleBar.center'),
      renderArea('titleBar.right'),
      {
        id: 'tool',
        area: 'titleBar.tools.right',
        data: {
          id: 'contract-probe:tool',
          label: 'Probe tool',
          icon: marker('titleBar.tools'),
          onSelect: () => {}
        }
      },
      {
        id: 'command',
        area: 'palette',
        data: { id: 'contract-probe.open', label: 'Open contract probe', run: () => {} }
      },
      {
        id: 'command',
        area: 'keybinds',
        data: {
          id: 'contract-probe.open',
          category: 'view',
          defaults: ['mod+alt+p'],
          label: 'Open contract probe',
          run: () => {}
        }
      },
      {
        id: 'theme',
        area: 'themes',
        data: {
          name: 'contract-probe',
          label: 'Contract probe',
          description: 'The probe theme: its own palette in both shells.',
          colors: {
            background: '#101014',
            foreground: '#e8e8ec',
            card: '#17171d',
            cardForeground: '#e8e8ec',
            muted: '#1d1d24',
            mutedForeground: '#9a9aa6',
            popover: '#17171d',
            popoverForeground: '#e8e8ec',
            primary: '#c8a24a',
            primaryForeground: '#101014',
            secondary: '#1d1d24',
            secondaryForeground: '#e8e8ec',
            accent: '#23232c',
            accentForeground: '#e8e8ec',
            border: '#2a2a33',
            input: '#2a2a33',
            ring: '#c8a24a',
            destructive: '#e5484d',
            destructiveForeground: '#ffffff'
          }
        }
      },
      renderArea('composer.top'),
      renderArea('composer.bottom'),
      renderArea('composer.underside'),
      renderArea('composer.leading'),
      renderArea('composer.actions'),
      {
        id: 'middleware',
        area: 'composer.middleware',
        data: { transform: text => text }
      },
      {
        id: 'attachments',
        area: 'composer.attachments',
        data: { provide: () => [] }
      },
      renderArea('composer.microActions'),
      {
        id: 'atCompletions',
        area: 'composer.atCompletions',
        data: { complete: () => [] }
      },
      {
        id: 'modelPill',
        area: 'composer.modelPill',
        data: { render: () => marker('composer.modelPill') }
      },
      {
        id: 'contextMenu',
        area: 'composer.contextMenu',
        data: { items: () => [] }
      },
      {
        id: 'row',
        area: 'modelMenu.row',
        data: { decorate: () => null }
      },
      {
        id: 'badges',
        area: 'kanban.card.badges',
        data: { decorate: () => null }
      },
      {
        id: 'directive',
        area: 'transcript.directives',
        data: { name: 'contract-probe', render: () => marker('transcript.directives') }
      },
      {
        id: 'toolMedia',
        area: 'transcript.toolMedia',
        data: { render: () => marker('transcript.toolMedia') }
      },
      dataRenderArea('chat.empty'),
      renderArea('appearance.extra'),
      {
        id: 'layout',
        area: 'layouts',
        data: { type: 'pane', id: 'contract-probe-layout' }
      }
    ])

    ctx.registerSettingsPage({
      id: 'settings',
      title: 'Contract probe',
      render: () => marker('settings.plugins')
    })
  }
}
