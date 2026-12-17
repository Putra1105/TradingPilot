import { Routes } from '@angular/router';

export const routes: Routes = [
  { path: '', pathMatch: 'full', redirectTo: 'ringkasan' },
  {
    path: 'ringkasan',
    title: 'Ringkasan · TradePilot',
    loadComponent: () => import('./pages/overview').then((m) => m.Overview),
  },
  {
    path: 'posisi',
    title: 'Posisi Berjalan · TradePilot',
    loadComponent: () => import('./pages/open-positions').then((m) => m.OpenPositions),
  },
  {
    path: 'riwayat',
    title: 'Riwayat Trade · TradePilot',
    loadComponent: () => import('./pages/history').then((m) => m.History),
  },
  {
    path: 'performa',
    title: 'Performa Grup · TradePilot',
    loadComponent: () => import('./pages/performance').then((m) => m.Performance),
  },
  {
    path: 'sinyal',
    title: 'Sinyal · TradePilot',
    loadComponent: () => import('./pages/signals').then((m) => m.Signals),
  },
  {
    path: 'pengaturan',
    title: 'Pengaturan · TradePilot',
    loadComponent: () => import('./pages/settings').then((m) => m.Settings),
  },
  {
    path: 'koneksi',
    title: 'Koneksi · TradePilot',
    loadComponent: () => import('./pages/connections').then((m) => m.Connections),
  },
  { path: '**', redirectTo: 'ringkasan' },
];
