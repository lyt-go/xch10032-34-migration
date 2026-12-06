import { request } from './client'
import { moduleMeta } from '@/data/modules'
import type { ActionResult, EntryRow, OverviewResult, PageResult } from '@/data/types'

export { moduleMeta }

export async function listEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<PageResult> {
  const query = new URLSearchParams(filters)
  query.set('size', '200')
  const items: EntryRow[] = []
  for (let page = 1; ; page++) {
    query.set('page', String(page))
    const response = await request(`/api/${key}?${query}`)
    if (!response.ok) throw new Error('业务数据读取失败')
    const result: PageResult = await response.json()
    items.push(...result.items)
    if (!result.items.length || items.length >= result.total) {
      return { ...result, items, total: items.length }
    }
  }
}

export async function createEntry(
  key: string,
  values: Record<string, string>,
): Promise<ActionResult> {
  const response = await request(`/api/${key}`, {
    method: 'POST',
    body: JSON.stringify({ values }),
  })
  return await response.json()
}

export async function runAction(
  key: string,
  id: number,
  action: string,
): Promise<ActionResult> {
  const response = await request(`/api/${key}/${id}/actions`, {
    method: 'POST',
    body: JSON.stringify({ action }),
  })
  return await response.json()
}

export async function downloadEntries(
  key: string,
  filters: Record<string, string> = {},
): Promise<void> {
  const query = new URLSearchParams(filters).toString()
  const response = await request(`/api/${key}/export?${query}`)
  if (!response.ok) throw new Error('业务数据导出失败')
  const url = URL.createObjectURL(await response.blob())
  const anchor = document.createElement('a')
  anchor.href = url
  anchor.download = `${key}.csv`
  document.body.appendChild(anchor)
  anchor.click()
  document.body.removeChild(anchor)
  URL.revokeObjectURL(url)
}

export type StoragePolicy = {
  module: string
  station: string
  representation: 'legacy' | 'record'
}

export type StorageStatus = {
  ok: boolean
  modules: { module: string; default: string; first_batch: string[]; record_rows: number }[]
  policies: StoragePolicy[]
}

export type StorageResult = {
  ok: boolean
  message: string
  module?: string
  station?: string
  representation?: string
  rows?: number
  conflicts?: Record<string, unknown>[]
}

export async function loadStorageStatus(module?: string): Promise<StorageStatus> {
  const query = module ? `?module=${encodeURIComponent(module)}` : ''
  const response = await request(`/api/storage/status${query}`)
  if (!response.ok) throw new Error('存储升级状态读取失败')
  return await response.json()
}

export async function runStorageAction(
  kind: 'switch' | 'verify' | 'rollback',
  module: string,
  station: string,
  code = '',
): Promise<StorageResult> {
  const response = await request(`/api/storage/${kind}`, {
    method: 'POST',
    body: JSON.stringify({ module, station, code }),
  })
  return await response.json()
}

export async function loadOverview(): Promise<OverviewResult> {
  const response = await request('/api/overview')
  if (!response.ok) throw new Error('运营概览读取失败')
  return await response.json()
}
