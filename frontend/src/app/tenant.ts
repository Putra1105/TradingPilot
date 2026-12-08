import { HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';

const STORAGE_KEY = 'tradepilot.tenantId';
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The tenant the dashboard shows. Kept in this browser only (no login exists yet). */
@Injectable({ providedIn: 'root' })
export class TenantStore {
  readonly tenantId = signal<string | null>(localStorage.getItem(STORAGE_KEY));

  set(id: string): boolean {
    const value = id.trim();
    if (!UUID_RE.test(value)) {
      return false;
    }
    localStorage.setItem(STORAGE_KEY, value);
    this.tenantId.set(value);
    return true;
  }

  clear(): void {
    localStorage.removeItem(STORAGE_KEY);
    this.tenantId.set(null);
  }
}

export const tenantInterceptor: HttpInterceptorFn = (req, next) => {
  const tenantId = inject(TenantStore).tenantId();
  if (!tenantId || !req.url.startsWith('/api/')) {
    return next(req);
  }
  return next(req.clone({ setHeaders: { 'X-Tenant-ID': tenantId } }));
};
