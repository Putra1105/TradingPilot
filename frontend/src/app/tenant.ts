import { HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { inject, Injectable, signal } from '@angular/core';
import { catchError, throwError } from 'rxjs';

const STORAGE_KEY = 'tradepilot.tenantId';
const UUID_RE = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

/** The tenant the dashboard shows (kept in this browser), and whether it must log in. */
@Injectable({ providedIn: 'root' })
export class TenantStore {
  readonly tenantId = signal<string | null>(localStorage.getItem(STORAGE_KEY));
  /** Set when the API answered 401: the tenant has a dashboard password. */
  readonly loginRequired = signal(false);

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
    this.loginRequired.set(false);
  }
}

export const tenantInterceptor: HttpInterceptorFn = (req, next) => {
  const store = inject(TenantStore);
  const tenantId = store.tenantId();
  if (!tenantId || !req.url.startsWith('/api/')) {
    return next(req);
  }
  return next(req.clone({ setHeaders: { 'X-Tenant-ID': tenantId } })).pipe(
    catchError((error: unknown) => {
      if (
        error instanceof HttpErrorResponse &&
        error.status === 401 &&
        !req.url.startsWith('/api/v1/auth/')
      ) {
        store.loginRequired.set(true);
      }
      return throwError(() => error);
    }),
  );
};
