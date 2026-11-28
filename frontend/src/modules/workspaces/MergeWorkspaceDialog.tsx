/**
 * 부서 합치기 — **무엇이 옮겨지는지 보고 누른다.**
 *
 * 자료가 매달린 부서는 지울 수 없다(그것이 맞다). 조직 개편으로 두 팀이 한 팀이
 * 되거나, 잘못 만든 부서에 자료가 먼저 쌓였을 때 이 창으로 옮긴다 — 기준정보의
 * 병합과 같은 무늬다.
 *
 * 대상을 고르면 **옮겨질 것의 목록**(표·건수)을 먼저 보여 준다. 서버의 삭제 검사와
 * 같은 자료다 — 미리보기와 실제 이동이 같은 눈으로 세어야 「미리보기엔 없더니」 가
 * 없다. 원본은 지워지지 않고 보관된다.
 */

import { Loader2, Merge } from 'lucide-react'
import { useEffect, useState } from 'react'

import { workspacesApi } from '@/modules/workspaces/api'
import type { MergeConflict, Reference, Workspace } from '@/modules/workspaces/api'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/shared/components/ui/select'

export function MergeWorkspaceDialog({
  workspace,
  candidates,
  onClose,
  onDone,
}: {
  /** 원본 — 이 부서의 자료가 옮겨지고, 이 부서는 보관된다. */
  workspace: Workspace | null
  /** 대상 후보(활성 부서 전체). 원본과 그 하위는 서버가 거절하지만 목록에서도 뺀다. */
  candidates: Workspace[]
  onClose: () => void
  onDone: () => void
}) {
  const [target, setTarget] = useState('')
  const [references, setReferences] = useState<Reference[] | null>(null)
  // **같은 이름이 양쪽에 있으면 서버가 거절한다**(부서 범위 유일). 눌러 봐야 알면
  // 늦으니 대상을 고르는 순간 물어본다.
  const [conflicts, setConflicts] = useState<MergeConflict[] | null>(null)
  const [moved, setMoved] = useState<Reference[] | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<Error | null>(null)

  useEffect(() => {
    setTarget('')
    setReferences(null)
    setMoved(null)
    setError(null)
    if (!workspace) return
    let alive = true
    // 무엇이 옮겨질지 — 삭제 검사와 같은 목록이다.
    void workspacesApi
      .references(workspace.slug)
      .then((rows) => alive && setReferences(rows))
      .catch((caught) =>
        alive ? setError(caught instanceof Error ? caught : new Error('읽지 못했습니다.')) : null
      )
    return () => {
      alive = false
    }
  }, [workspace])

  useEffect(() => {
    setConflicts(null)
    if (!workspace || !target) return
    let alive = true
    void workspacesApi
      .mergeConflicts(workspace.slug, target)
      .then((rows) => alive && setConflicts(rows))
      // 못 읽었으면 「충돌 없음」 이 아니다(2026-11-28 전반 점검) — 빈 목록으로 두면 그렇게 보였다.
      .catch((caught: unknown) => {
        if (!alive) return
        setConflicts(null)
        setError(caught instanceof Error ? caught : new Error('충돌 목록을 읽지 못했습니다.'))
      })
    return () => {
      alive = false
    }
  }, [workspace, target])

  async function run() {
    if (!workspace || !target) return
    setBusy(true)
    setError(null)
    try {
      setMoved(await workspacesApi.merge(workspace.slug, target))
      onDone()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('합치지 못했습니다.'))
    } finally {
      setBusy(false)
    }
  }

  const total = (references ?? []).reduce((sum, one) => sum + one.count, 0)
  // **원본의 하위도 후보에서 뺀다.** 서버가 거절하긴 하지만(순환), 고를 수 있는데
  // 눌러 봐야 실패하는 목록이 가장 나쁘다 — 트리를 따라 내려가며 거른다.
  const descendants = new Set<string>()
  if (workspace) {
    descendants.add(workspace.slug)
    let grew = true
    while (grew) {
      grew = false
      for (const one of candidates) {
        if (one.parent_slug && descendants.has(one.parent_slug) && !descendants.has(one.slug)) {
          descendants.add(one.slug)
          grew = true
        }
      }
    }
  }
  const options = candidates.filter((one) => !descendants.has(one.slug) && one.is_active)

  return (
    <Dialog open={workspace !== null} onOpenChange={(next) => !next && onClose()}>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>「{workspace?.name}」 을 다른 부서로 병합</DialogTitle>
          <DialogDescription>
            이 부서의 자료가 전부 대상 부서 소속이 되고, 멤버도 옮겨 갑니다(양쪽에 다
            있던 사람은 한 명으로 — 관리자는 관리자로 남습니다). 이 부서는 빈 채로
            보관되며, 그 뒤에 지울 수 있습니다.
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3">
          <ErrorNotice error={error} />

          {moved ? (
            <p className="text-sm">
              <b className="text-emerald-700 dark:text-emerald-500">옮겼습니다.</b>{' '}
              {moved.reduce((sum, one) => sum + one.count, 0).toLocaleString('ko-KR')}건이 대상
              부서 소속이 됐습니다. 「{workspace?.name}」 은 보관되었습니다.
            </p>
          ) : (
            <>
              {/* **옮겨질 것을 이름과 수로 보여 준다.** 총계만 적으면 「그 안에
                  뭐가 있는데」 를 사람이 확인할 길이 없다. */}
              {references && references.length > 0 && (
                <div className="rounded-md border p-2 text-xs">
                  <p className="mb-1 font-medium">
                    옮겨질 자료 {total.toLocaleString('ko-KR')}건
                  </p>
                  {references.map((one) => (
                    <p key={`${one.table}.${one.column}`} className="text-muted-foreground">
                      {one.label ?? one.table} · {one.count.toLocaleString('ko-KR')}건
                    </p>
                  ))}
                </div>
              )}
              {references && references.length === 0 && (
                <p className="text-muted-foreground text-xs">
                  이 부서에 매달린 자료가 없습니다 — 합칠 것 없이 바로 지워도 되는
                  상태입니다.
                </p>
              )}

              {conflicts && conflicts.length > 0 && (
                <div
                  role="alert"
                  className="rounded-md border border-amber-500/40 bg-amber-500/5 p-2 text-xs text-amber-800 dark:text-amber-400"
                >
                  <p className="font-medium">양쪽에 같은 이름이 있어 합칠 수 없습니다.</p>
                  {conflicts.map((one) => (
                    <p key={one.label}>
                      {one.label} {one.names.length}건: {one.names.slice(0, 5).join(', ')}
                      {one.names.length > 5 && ' …'}
                    </p>
                  ))}
                  <p className="mt-1">먼저 한쪽을 지우거나 이름을 바꾼 뒤 다시 합치세요.</p>
                </div>
              )}

              <Select value={target} onValueChange={setTarget}>
                <SelectTrigger aria-label="합칠 대상 부서">
                  <SelectValue placeholder="어느 부서로 합칠까요" />
                </SelectTrigger>
                <SelectContent>
                  {options.map((one) => (
                    <SelectItem key={one.slug} value={one.slug}>
                      {one.name}
                      <span className="text-muted-foreground ml-1 text-xs">({one.slug})</span>
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </>
          )}
        </div>

        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={busy}>
            {moved ? '닫기' : '취소'}
          </Button>
          {!moved && (
            <Button
              onClick={() => void run()}
              // 충돌을 모르면(읽는 중 · 못 읽음) 합치지 않는다 — 서버가 최종 판정하지만 화면이 「없음」 으로 읽게 두지 않는다.
              disabled={busy || !target || conflicts === null || conflicts.length > 0}
            >
              {busy ? <Loader2 className="size-4 animate-spin" /> : <Merge className="size-4" />}
              {total > 0 ? `${total.toLocaleString('ko-KR')}건을 옮기고 병합` : '병합'}
            </Button>
          )}
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
