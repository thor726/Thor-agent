'use client'

import { Dialog as SheetPrimitive } from 'radix-ui'
import * as React from 'react'

import { Codicon } from '@/components/ui/codicon'
import { useI18n } from '@/i18n'
import { cn } from '@/lib/utils'

interface SheetExitContextValue {
  registerExit: (callback: (() => void) | undefined) => void
}

const SheetExitContext = React.createContext<SheetExitContextValue>({ registerExit: () => {} })

function Sheet({ defaultOpen = false, onOpenChange, open: openProp, ...props }: React.ComponentProps<typeof SheetPrimitive.Root>) {
  const [uncontrolledOpen, setUncontrolledOpen] = React.useState(defaultOpen)
  const isControlled = openProp !== undefined
  const open = isControlled ? openProp : uncontrolledOpen
  const exitRef = React.useRef<(() => void) | undefined>(undefined)
  const wasOpenRef = React.useRef(open)

  // The exit payload (useSheetExitPayload) is released once the close animation
  // has had its run; classic sheets keep their own animation either way.
  React.useEffect(() => {
    if (wasOpenRef.current && !open && exitRef.current) {
      const callback = exitRef.current
      const timer = setTimeout(callback, 320)

      return () => clearTimeout(timer)
    }

    wasOpenRef.current = open

    return undefined
  }, [open])

  const exitContext = React.useMemo<SheetExitContextValue>(
    () => ({
      registerExit: callback => {
        exitRef.current = callback
      }
    }),
    []
  )

  return (
    <SheetExitContext.Provider value={exitContext}>
      <SheetPrimitive.Root
        data-slot="sheet"
        onOpenChange={next => {
          if (!isControlled) {
            setUncontrolledOpen(next)
          }

          onOpenChange?.(next)
        }}
        open={open}
        {...props}
      />
    </SheetExitContext.Provider>
  )
}

/** Keep the last non-null payload mounted through the sheet's exit animation:
 *  render `payload`, and give `release` to `SheetContent`'s `onExitComplete`. */
function useSheetExitPayload<T extends object>(live: T | null): { payload: T | null; release: () => void } {
  const [retained, setRetained] = React.useState<T | null>(null)

  React.useEffect(() => {
    if (live) {
      setRetained(live)
    }
  }, [live])

  const release = React.useCallback(() => setRetained(null), [])

  return { payload: live ?? retained, release }
}

function SheetTrigger({ ...props }: React.ComponentProps<typeof SheetPrimitive.Trigger>) {
  return <SheetPrimitive.Trigger data-slot="sheet-trigger" {...props} />
}

function SheetClose({ ...props }: React.ComponentProps<typeof SheetPrimitive.Close>) {
  return <SheetPrimitive.Close data-slot="sheet-close" {...props} />
}

interface SheetCloseButtonProps extends Omit<React.ComponentProps<'button'>, 'children'> {
  asDialogClose?: boolean
  srLabel?: string
}

/** The redesign sheets' own close affordance, placed by the sheet's layout
 *  (showCloseButton={false}) instead of floating over the content. */
function SheetCloseButton({ asDialogClose = false, className, srLabel, ...props }: SheetCloseButtonProps) {
  const icon = (
    <svg aria-hidden="true" className="sheet-close-icon" data-slot="sheet-close-icon" viewBox="0 0 16 16">
      <line data-sheet-close-stroke="0" x1="3" x2="13" y1="3" y2="13" />
      <line data-sheet-close-stroke="1" x1="13" x2="3" y1="3" y2="13" />
    </svg>
  )

  if (asDialogClose) {
    return (
      <SheetPrimitive.Close
        className={cn('sheet-close-button', className)}
        data-slot="sheet-close-button"
        {...props}
      >
        {icon}
        {srLabel ? <span className="sr-only">{srLabel}</span> : null}
      </SheetPrimitive.Close>
    )
  }

  return (
    <button className={cn('sheet-close-button', className)} data-slot="sheet-close-button" type="button" {...props}>
      {icon}
      {srLabel ? <span className="sr-only">{srLabel}</span> : null}
    </button>
  )
}

function SheetPortal({ ...props }: React.ComponentProps<typeof SheetPrimitive.Portal>) {
  return <SheetPrimitive.Portal data-slot="sheet-portal" {...props} />
}

function SheetOverlay({ className, ...props }: React.ComponentProps<typeof SheetPrimitive.Overlay>) {
  return (
    <SheetPrimitive.Overlay
      className={cn(
        'fixed inset-0 z-50 bg-black/22 backdrop-blur-[0.125rem] data-[state=closed]:animate-out data-[state=closed]:fade-out-0 data-[state=open]:animate-in data-[state=open]:fade-in-0',
        className
      )}
      data-slot="sheet-overlay"
      {...props}
    />
  )
}

function SheetContent({
  className,
  children,
  onExitComplete,
  side = 'right',
  showCloseButton = true,
  ...props
}: React.ComponentProps<typeof SheetPrimitive.Content> & {
  onExitComplete?: () => void
  side?: 'top' | 'right' | 'bottom' | 'left'
  showCloseButton?: boolean
}) {
  const { t } = useI18n()
  const { registerExit } = React.useContext(SheetExitContext)

  React.useEffect(() => {
    registerExit(onExitComplete)

    return () => registerExit(undefined)
  }, [onExitComplete, registerExit])

  return (
    <SheetPortal>
      <SheetOverlay />
      <SheetPrimitive.Content
        className={cn(
          'fixed z-50 flex flex-col gap-3 border-(--ui-stroke-secondary) bg-(--ui-sidebar-surface-background) text-[length:var(--conversation-text-font-size)] shadow-md transition ease-in-out data-[state=closed]:animate-out data-[state=closed]:duration-300 data-[state=open]:animate-in data-[state=open]:duration-500',
          side === 'right' &&
            'inset-y-0 right-0 h-full w-3/4 border-l data-[state=closed]:slide-out-to-right data-[state=open]:slide-in-from-right sm:max-w-sm',
          side === 'left' &&
            'inset-y-0 left-0 h-full w-3/4 border-r data-[state=closed]:slide-out-to-left data-[state=open]:slide-in-from-left sm:max-w-sm',
          side === 'top' &&
            'inset-x-0 top-0 h-auto border-b data-[state=closed]:slide-out-to-top data-[state=open]:slide-in-from-top',
          side === 'bottom' &&
            'inset-x-0 bottom-0 h-auto border-t data-[state=closed]:slide-out-to-bottom data-[state=open]:slide-in-from-bottom',
          className
        )}
        data-slot="sheet-content"
        {...props}
      >
        {children}
        {showCloseButton && (
          <SheetPrimitive.Close
            aria-label={t.common.close}
            className="absolute top-3 right-3 rounded-md p-1 text-(--ui-text-tertiary) opacity-70 ring-offset-background transition-opacity hover:bg-(--chrome-action-hover) hover:text-foreground hover:opacity-100 focus:ring-2 focus:ring-ring focus:ring-offset-2 focus:outline-hidden disabled:pointer-events-none data-[state=open]:bg-secondary"
          >
            <Codicon name="close" size="1rem" />
            <span className="sr-only">{t.common.close}</span>
          </SheetPrimitive.Close>
        )}
      </SheetPrimitive.Content>
    </SheetPortal>
  )
}

function SheetHeader({ className, ...props }: React.ComponentProps<'div'>) {
  return <div className={cn('flex flex-col gap-1 p-3', className)} data-slot="sheet-header" {...props} />
}

function SheetFooter({ className, ...props }: React.ComponentProps<'div'>) {
  return <div className={cn('mt-auto flex flex-col gap-2 p-3', className)} data-slot="sheet-footer" {...props} />
}

function SheetTitle({ className, ...props }: React.ComponentProps<typeof SheetPrimitive.Title>) {
  return (
    <SheetPrimitive.Title
      className={cn('text-[0.9375rem] font-semibold text-foreground', className)}
      data-slot="sheet-title"
      {...props}
    />
  )
}

function SheetDescription({ className, ...props }: React.ComponentProps<typeof SheetPrimitive.Description>) {
  return (
    <SheetPrimitive.Description
      className={cn(
        'text-[length:var(--conversation-caption-font-size)] leading-(--conversation-caption-line-height) text-(--ui-text-tertiary)',
        className
      )}
      data-slot="sheet-description"
      {...props}
    />
  )
}

export {
  Sheet,
  SheetClose,
  SheetCloseButton,
  SheetContent,
  SheetDescription,
  SheetFooter,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
  useSheetExitPayload
}
