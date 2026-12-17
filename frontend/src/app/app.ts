import { Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';

import { TenantStore } from './tenant';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, FormsModule],
  templateUrl: './app.html',
  styleUrl: './app.css',
})
export class App {
  protected readonly tenant = inject(TenantStore);
  protected readonly tenantInput = signal('');
  protected readonly tenantError = signal('');

  protected readonly nav = [
    { path: '/ringkasan', label: 'Ringkasan', icon: '◎' },
    { path: '/posisi', label: 'Posisi Berjalan', icon: '▶' },
    { path: '/riwayat', label: 'Riwayat Trade', icon: '☰' },
    { path: '/performa', label: 'Performa Grup', icon: '★' },
    { path: '/sinyal', label: 'Sinyal', icon: '✉' },
    { path: '/pengaturan', label: 'Pengaturan', icon: '⚙' },
    { path: '/koneksi', label: 'Koneksi', icon: '⇄' },
  ];

  protected saveTenant(): void {
    if (this.tenant.set(this.tenantInput())) {
      this.tenantError.set('');
    } else {
      this.tenantError.set('Format Tenant ID tidak valid (contoh: 3cac4d66-ae35-...).');
    }
  }
}
