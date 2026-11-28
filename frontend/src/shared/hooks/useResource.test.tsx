/**
 * `useResource` — 다른 대상을 읽다 실패하면 옛 대상의 데이터를 두지 않는다(2026-11-28 전반 점검).
 * 재료 B 를 못 읽어도 머리 · 수정 단추 · 선언 물성 저장이 재료 A 의 것으로 남았다.
 */

import { renderHook, waitFor } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { useResource } from '@/shared/hooks/useResource'

describe('useResource', () => {
  it('다른 대상을 못 읽으면 옛 데이터를 비우고, 같은 대상을 다시 읽다 실패하면 둔다', async () => {
    const load = (id: string) =>
      id === 'B' ? Promise.reject(new Error('못 읽음')) : Promise.resolve(`재료 ${id}`)
    const { result, rerender } = renderHook(({ id }) => useResource(() => load(id), [id]), {
      initialProps: { id: 'A' },
    })
    await waitFor(() => expect(result.current.data).toBe('재료 A'))

    rerender({ id: 'B' })
    await waitFor(() => expect(result.current.error?.message).toBe('못 읽음'))
    expect(result.current.data).toBeNull()
  })

  it('같은 대상을 다시 읽다 실패하면 보던 것을 그대로 둔다', async () => {
    let fail = false
    const { result } = renderHook(() =>
      useResource(() => (fail ? Promise.reject(new Error('잠깐 실패')) : Promise.resolve(1)), [])
    )
    await waitFor(() => expect(result.current.data).toBe(1))
    fail = true
    result.current.reload()
    await waitFor(() => expect(result.current.error?.message).toBe('잠깐 실패'))
    expect(result.current.data).toBe(1)
  })
})
