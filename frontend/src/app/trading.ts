import { inject, Injectable, signal } from '@angular/core';

import { Api } from './api';
import { ModeInfo } from './models';

/** The tenant's execution mode, shared by the sidebar and the settings page. */
@Injectable({ providedIn: 'root' })
export class TradingStore {
  private readonly api = inject(Api);
  readonly info = signal<ModeInfo | null>(null);

  refresh(): void {
    this.api.mode().subscribe({
      next: (info) => this.info.set(info),
      error: () => this.info.set(null),
    });
  }

  set(info: ModeInfo): void {
    this.info.set(info);
  }
}
