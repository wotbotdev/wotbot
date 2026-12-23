'use client';

import { History, Loader2, Pencil, RotateCcw, X } from 'lucide-react';
import { useCallback, useEffect, useState } from 'react';
import { toast } from 'sonner';

import { PanelShareDialog } from '@/components/panels/panel-share-dialog';
import { SavedPanelFrame } from '@/components/panels/panel-frame';
import {
  type PanelRecord,
  type PanelVersion,
  fetchPanelVersions,
  restorePanelVersion,
  updatePanel,
} from '@/lib/panels-api';
import { useSession } from '@/components/session-provider';
import { Button } from '@/components/ui/button';
import {
  Drawer,
  DrawerClose,
  DrawerContent,
  DrawerDescription,
  DrawerHeader,
  DrawerTitle,
} from '@/components/ui/drawer';
import { Input } from '@/components/ui/input';
import {
  Popover,
  PopoverContent,
  PopoverHeader,
  PopoverTitle,
  PopoverTrigger,
} from '@/components/ui/popover';

function formatVersionDate(value: string | null): string {
  if (!value) {
    return 'Unknown time';
  }
  return new Intl.DateTimeFormat(undefined, {
    dateStyle: 'medium',
    timeStyle: 'short',
  }).format(new Date(value));
}

function versionSourceLabel(source: string): string {
  switch (source) {
    case 'initial':
      return 'Initial version';
    case 'ai':
      return 'AI edit';
    case 'restore':
      return 'Restored';
    default:
      return 'Manual edit';
  }
}

export function PanelDrawer({
  panel,
  open,
  onOpenChange,
  onChanged,
}: {
  panel: PanelRecord;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onChanged: (updated: PanelRecord) => void;
}) {
  const { can } = useSession();
  const manages = panel.access === 'manage';
  const mayChange = manages && can('things:write');
  // Bumped on every successful edit to force the live iframe to reload.
  const [version, setVersion] = useState(0);
  const [renameOpen, setRenameOpen] = useState(false);
  const [historyOpen, setHistoryOpen] = useState(false);
  const [title, setTitle] = useState(panel.title);
  const [isRenaming, setIsRenaming] = useState(false);

  // Version history state
  const [versions, setVersions] = useState<PanelVersion[]>([]);
  const [versionsLoaded, setVersionsLoaded] = useState(false);
  const [isVersionsLoading, setIsVersionsLoading] = useState(false);
  const [restoringVersionId, setRestoringVersionId] = useState<string | null>(
    null,
  );

  useEffect(() => {
    setTitle(panel.title);
  }, [panel.title]);

  useEffect(() => {
    if (!open) {
      setRenameOpen(false);
      setHistoryOpen(false);
      setVersions([]);
      setVersionsLoaded(false);
    }
  }, [open]);

  const applied = useCallback(
    (updated: PanelRecord, options: { reloadFrame?: boolean } = {}) => {
      onChanged(updated);
      if (options.reloadFrame ?? true) {
        setVersion((v) => v + 1);
      }
      setVersionsLoaded(false);
    },
    [onChanged],
  );

  const loadVersions = useCallback(async () => {
    setIsVersionsLoading(true);
    try {
      setVersions(await fetchPanelVersions(panel.id));
      setVersionsLoaded(true);
    } catch (error) {
      toast.error(
        error instanceof Error ? error.message : 'Failed to load panel history',
      );
    } finally {
      setIsVersionsLoading(false);
    }
  }, [panel.id]);

  const handleRenameOpenChange = (nextOpen: boolean) => {
    setRenameOpen(nextOpen);
    if (nextOpen) {
      setHistoryOpen(false);
      setTitle(panel.title);
    }
  };

  const handleHistoryOpenChange = (nextOpen: boolean) => {
    setHistoryOpen(nextOpen);
    if (nextOpen) {
      setRenameOpen(false);
      if (!versionsLoaded) {
        void loadVersions();
      }
    }
  };

  const handleRename = async () => {
    const nextTitle = title.trim();
    if (!nextTitle) {
      toast.error('Title is required');
      setTitle(panel.title);
      return;
    }
    if (nextTitle === panel.title) {
      setRenameOpen(false);
      return;
    }
    setIsRenaming(true);
    try {
      applied(await updatePanel(panel.id, { title: nextTitle }), {
        reloadFrame: false,
      });
      if (historyOpen) {
        void loadVersions();
      }
      setRenameOpen(false);
      toast.success('Renamed');
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Rename failed');
    } finally {
      setIsRenaming(false);
    }
  };

  const handleRestoreVersion = async (panelVersion: PanelVersion) => {
    setRestoringVersionId(panelVersion.id);
    try {
      const updated = await restorePanelVersion(panel.id, panelVersion.id);
      applied(updated);
      await loadVersions();
      toast.success('Version restored');
    } catch (error) {
      toast.error(error instanceof Error ? error.message : 'Restore failed');
    } finally {
      setRestoringVersionId(null);
    }
  };

  const currentVersion = versions[0]?.version;

  const frame = (
    <SavedPanelFrame
      key={version}
      capabilities={panel.capabilities}
      className="h-full min-h-[20rem] w-full rounded-lg"
      panelId={panel.id}
      title={panel.title}
    />
  );

  return (
    <Drawer
      direction="right"
      handleOnly
      onOpenChange={onOpenChange}
      open={open}
    >
      <DrawerContent
        className="h-full gap-0 overflow-hidden p-0"
        style={{ width: 'min(100vw, 88rem)', maxWidth: 'none' }}
      >
        <DrawerHeader className="flex-row items-center justify-between gap-3 border-b border-border/55 px-4 py-2.5">
          <div className="min-w-0">
            <DrawerTitle className="truncate text-sm font-medium">
              {panel.title}
            </DrawerTitle>
            {manages ? null : (
              <p className="text-xs text-muted-foreground">
                Shared with you to {panel.access}
              </p>
            )}
          </div>
          <DrawerDescription className="sr-only">
            Open the panel, rename it or restore a previous version.
          </DrawerDescription>
          <div className="flex shrink-0 items-center gap-1.5">
            {manages ? (
              <PanelShareDialog panelId={panel.id} panelTitle={panel.title} />
            ) : null}
            {mayChange ? (
              <Popover open={renameOpen} onOpenChange={handleRenameOpenChange}>
                <PopoverTrigger asChild>
                  <Button
                    aria-label="Rename panel"
                    size="sm"
                    type="button"
                    variant={renameOpen ? 'secondary' : 'ghost'}
                  >
                    <Pencil className="size-3.5" />
                    <span className="hidden sm:inline">Rename</span>
                  </Button>
                </PopoverTrigger>
                <PopoverContent align="end" className="z-[60] w-80">
                  <PopoverHeader>
                    <PopoverTitle>Rename Panel</PopoverTitle>
                  </PopoverHeader>
                  <form
                    className="space-y-3"
                    onSubmit={(event) => {
                      event.preventDefault();
                      void handleRename();
                    }}
                  >
                    <Input
                      autoFocus
                      aria-label="Panel title"
                      disabled={isRenaming}
                      onChange={(event) => setTitle(event.target.value)}
                      value={title}
                    />
                    <div className="flex justify-end gap-2">
                      <Button
                        disabled={isRenaming}
                        onClick={() => {
                          setTitle(panel.title);
                          setRenameOpen(false);
                        }}
                        type="button"
                        variant="outline"
                      >
                        Cancel
                      </Button>
                      <Button disabled={isRenaming} type="submit">
                        {isRenaming ? (
                          <Loader2 className="size-4 animate-spin" />
                        ) : null}
                        {isRenaming ? 'Saving...' : 'Save'}
                      </Button>
                    </div>
                  </form>
                </PopoverContent>
              </Popover>
            ) : null}

            {manages ? (
              <Popover
                open={historyOpen}
                onOpenChange={handleHistoryOpenChange}
              >
                <PopoverTrigger asChild>
                  <Button
                    aria-label="Open panel history"
                    size="sm"
                    type="button"
                    variant={historyOpen ? 'secondary' : 'ghost'}
                  >
                    <History className="size-3.5" />
                    <span className="hidden sm:inline">History</span>
                  </Button>
                </PopoverTrigger>
                <PopoverContent
                  align="end"
                  className="z-[60] w-96 max-w-[calc(100vw-2rem)]"
                >
                  <PopoverHeader>
                    <PopoverTitle>Panel History</PopoverTitle>
                  </PopoverHeader>
                  <div className="max-h-[22rem] overflow-y-auto pr-1">
                    {isVersionsLoading ? (
                      <div className="flex h-24 items-center justify-center text-sm text-muted-foreground">
                        <Loader2 className="mr-2 size-4 animate-spin" />
                        Loading history
                      </div>
                    ) : versions.length > 0 ? (
                      <div className="space-y-1.5">
                        {versions.map((panelVersion) => {
                          const isCurrent =
                            panelVersion.version === currentVersion;
                          const isRestoring =
                            restoringVersionId === panelVersion.id;
                          return (
                            <div
                              className="flex items-center justify-between gap-3 rounded-md border border-border/70 px-2.5 py-2"
                              key={panelVersion.id}
                            >
                              <div className="min-w-0">
                                <div className="flex items-center gap-2">
                                  <span className="text-xs font-medium">
                                    Version {panelVersion.version}
                                  </span>
                                  {isCurrent ? (
                                    <span className="rounded-full bg-secondary px-1.5 py-0.5 text-[10px] font-medium text-secondary-foreground">
                                      Current
                                    </span>
                                  ) : null}
                                </div>
                                <div className="truncate text-xs text-muted-foreground">
                                  {versionSourceLabel(panelVersion.source)} -{' '}
                                  {formatVersionDate(panelVersion.created_at)}
                                </div>
                                <div className="truncate text-xs text-muted-foreground/85">
                                  {panelVersion.title}
                                </div>
                              </div>
                              <Button
                                aria-label={`Restore version ${panelVersion.version}`}
                                disabled={
                                  !mayChange ||
                                  isCurrent ||
                                  restoringVersionId !== null
                                }
                                onClick={() =>
                                  void handleRestoreVersion(panelVersion)
                                }
                                size="icon-sm"
                                type="button"
                                variant="ghost"
                              >
                                {isRestoring ? (
                                  <Loader2 className="size-4 animate-spin" />
                                ) : (
                                  <RotateCcw className="size-4" />
                                )}
                              </Button>
                            </div>
                          );
                        })}
                      </div>
                    ) : (
                      <div className="rounded-md border border-dashed px-3 py-6 text-center text-sm text-muted-foreground">
                        No saved versions yet.
                      </div>
                    )}
                  </div>
                </PopoverContent>
              </Popover>
            ) : null}

            <DrawerClose asChild>
              <Button
                aria-label="Close"
                size="icon-sm"
                type="button"
                variant="ghost"
              >
                <X className="size-3.5" />
              </Button>
            </DrawerClose>
          </div>
        </DrawerHeader>

        <div className="min-h-0 flex-1 bg-muted/25">
          <div className="h-full p-2 sm:p-3">{frame}</div>
        </div>
      </DrawerContent>
    </Drawer>
  );
}
