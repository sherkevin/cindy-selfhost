import { FileText } from 'lucide-react';

/**
 * Public entry from a normal task row/detail to the device-bound read-only file
 * browser. The Host route is same-origin and redirects to the authenticated
 * device file entry; this component never handles credentials or file bytes.
 */
export function DeviceTaskFilesLink({ taskId, workDir }: { taskId: string; workDir?: string | null }) {
  if (typeof window === 'undefined' || !/^https?:$/.test(window.location.protocol)) return null;
  const href = `/selfhost-web/device-files?task=${encodeURIComponent(taskId)}${workDir ? `&workdir=${encodeURIComponent(workDir)}` : ''}`;
  return (
    <a
      data-testid="device-task-files"
      href={href}
      target="_blank"
      rel="noreferrer"
      className="inline-flex h-6 max-w-full shrink-0 items-center gap-1 rounded-full bg-[var(--surface-chip)] px-2.5 text-11 text-[var(--text-secondary)] underline-offset-2 hover:text-[var(--text-primary)] hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--focus-ring)]"
    >
      <FileText size={12} aria-hidden="true" />
      设备文件
    </a>
  );
}
