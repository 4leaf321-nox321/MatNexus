/**
 * 시험 종류 정의 편집.
 *
 * **잠근 것은 이유와 함께 잠근다.** 등록된 시험이 있으면 채널의 key·단위·차원을
 * 못 바꾸는데, 그냥 회색으로만 만들면 사람은 고장인 줄 안다. 왜 잠겼는지 옆에
 * 적어 둔다.
 *
 * 잠그는 이유:
 *   key      Parquet 컬럼 이름이자 `Curve.channels` 의 값이다. 바꾸면 저장된
 *            곡선을 못 읽고, 오류가 아니라 조용히 "채널 없음" 이 된다.
 *   si_unit  저장된 숫자는 그대로인데 뜻이 바뀐다 — 3466.4 N 이 3466.4 kN 이
 *            된다. **숫자가 그대로라 화면 어디에도 티가 안 난다.**
 *
 * 라벨·정렬·필수여부는 언제든 바꾼다. 해석을 바꾸지 않기 때문이다.
 */

import { useEffect, useState } from 'react'
import { Lock, Plus, Rows3, Trash2 } from 'lucide-react'

import { RegisteringWorkspaceField } from '@/modules/workspaces/RegisteringWorkspaceField'
import { defaultRegisteringSlug } from '@/modules/workspaces/registering'
import { testsApi } from '@/modules/tests/api'
import { useAuth } from '@/shared/auth/AuthContext'
import type { Parser, StandardCondition, TestType, TestTypeCapability } from '@/modules/tests/api'
import { CAPABILITIES, missingFor } from '@/modules/tests/capabilities'
import { toChannelKey } from '@/modules/tests/keys'
import { DIMENSIONS, SI_BY_DIMENSION, VALUE_TYPES, display } from '@/shared/units'
import { ErrorNotice } from '@/shared/components/ErrorNotice'
import { Badge } from '@/shared/components/ui/badge'
import { Button } from '@/shared/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/shared/components/ui/dialog'
import { Input } from '@/shared/components/ui/input'
import { Label } from '@/shared/components/ui/label'
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/shared/components/ui/select'
import { BulkRowsDialog } from '@/modules/tests/BulkRowsDialog'
import type { ParsedRow } from '@/modules/tests/typeRows'
import { useResource } from '@/shared/hooks/useResource'

interface ChannelRow {
  key: string
  label: string
  dimension: string
  si_unit: string
  is_required: boolean
  /** 이미 저장돼 있던 채널인가. 데이터가 있으면 이런 줄만 잠긴다. */
  existing: boolean
}

interface ConditionRow {
  key: string
  label: string
  value_type: string
  dimension: string | null
  si_unit: string | null
  is_required: boolean
  /** 어느 표준 조건인가. **비우면 서버가 이름으로 짐작한다**(`temp` → 온도). */
  canonical_key: string | null
  /**
   * 「선택」 조건의 보기 — 쉼표로 적은 글자 그대로. **받은 것을 그대로 돌려보낸다**(2026-11-28):
   * 전에는 늘 `null` 을 보내 라벨만 고쳐도 DMA 「변형 모드」 의 보기가 지워졌다.
   */
  choices: string
  existing: boolean
}

/** 쉼표로 적은 보기를 목록으로 — 빈 것 · 겹친 것은 뺀다. */
function choiceList(text: string): string[] {
  return [...new Set(text.split(',').map((one) => one.trim()).filter(Boolean))]
}

interface Props {
  /** 없으면 새로 만든다. */
  type: TestType | null
  open: boolean
  onClose: () => void
  onSaved: () => void
}

export function TestTypeEditor({ type, open, onClose, onSaved }: Props) {
  const { user } = useAuth()
  const parsers = useResource(
    () => (open ? testsApi.parsers() : Promise.resolve([])),
    [open]
  )
  // **표준 조건 목록은 서버가 준다.** 화면이 적어 두면 조건을 더할 때 화면이 뒤처진다.
  const standardConditions = useResource(
    () => (open ? testsApi.standardConditions() : Promise.resolve([])),
    [open]
  )
  /** 등록 부서 — `null` 이면 부서 없이(자료 관리자만). 권한이 아니다(ADR 0035 3단계). */
  const [owner, setOwner] = useState<string | null>(null)
  const [form, setForm] = useState({
    key: '',
    label: '',
    abbr: '',
    description: '',
    parser_key: '',
    is_active: true,
  })
  const [channels, setChannels] = useState<ChannelRow[]>([])
  const [conditions, setConditions] = useState<ConditionRow[]>([])
  /** 여러 개 넣기 모달을 어느 목록에 열었나. */
  const [bulk, setBulk] = useState<BulkKind>(null)
  const [error, setError] = useState<Error | null>(null)
  const [saving, setSaving] = useState(false)

  const creating = type === null
  const locked = (type?.run_count ?? 0) > 0

  useEffect(() => {
    if (!open) return
    setError(null)
    setOwner(type ? type.owner_workspace_slug : defaultRegisteringSlug(user))
    setForm({
      key: type?.key ?? '',
      label: type?.label ?? '',
      abbr: type?.abbr ?? '',
      description: type?.description ?? '',
      parser_key: type?.parser_key ?? '',
      is_active: type?.is_active ?? true,
    })
    setChannels(
      (type?.channels ?? []).map((channel) => ({
        key: channel.key,
        label: channel.label,
        dimension: channel.dimension,
        si_unit: channel.si_unit,
        is_required: channel.is_required,
        existing: true,
      }))
    )
    setConditions(
      (type?.conditions ?? []).map((field) => ({
        key: field.key,
        label: field.label,
        value_type: field.value_type,
        dimension: field.dimension,
        si_unit: field.si_unit,
        is_required: field.is_required,
        canonical_key: field.canonical_key ?? null,
        choices: (field.choices ?? []).join(', '),
        existing: true,
      }))
    )
    // `user` 는 일부러 안 건다 — 토큰이 갱신될 때마다 로그인 정보가 새로 오는데, 그때마다
    // 쓰던 폼이 처음으로 돌아가면 안 된다. 등록 부서의 기본값은 열 때 한 번 정한다.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, type])

  async function save() {
    setSaving(true)
    setError(null)
    try {
      const payload = {
        label: form.label,
        abbr: form.abbr,
        description: form.description || null,
        parser_key: form.parser_key || null,
        is_active: form.is_active,
        // **차례도 받은 것을 그대로.** 늘 0 을 보내 라벨만 고쳐도 종류가 목록 맨 앞으로 갔다.
        sort_order: type?.sort_order ?? 0,
        // **받은 것을 그대로 돌려보낸다.** 정의는 한 벌 통째로 갈아 끼우므로
        // `null` 을 박으면 부서가 올려 둔 한도가 저장 한 번에 사라진다.
        // `null` 자체는 "전역 설정을 따른다" 는 뜻이라 새로 만들 때는 맞다.
        max_upload_bytes: type?.max_upload_bytes ?? null,
        channels: channels.map((channel, index) => ({
          key: channel.key,
          label: channel.label,
          dimension: channel.dimension,
          si_unit: channel.si_unit,
          is_required: channel.is_required,
          sort_order: index * 10,
        })),
        conditions: conditions.map((field, index) => ({
          key: field.key,
          label: field.label,
          value_type: field.value_type,
          dimension: field.dimension,
          si_unit: field.si_unit,
          choices: field.value_type === 'choice' ? choiceList(field.choices) : null,
          is_required: field.is_required,
          sort_order: index * 10,
          canonical_key: field.canonical_key,
        })),
      }
      if (creating) {
        await testsApi.createType({
          ...payload,
          key: form.key,
          owner_workspace_slug: owner,
        })
      } else {
        // **열었을 때 받은 리비전을 그대로 돌려보낸다**(ADR 0015). 그사이 남이
        // 고쳤으면 서버가 409 로 막는다 — 이 정의는 한 벌 통째로 갈아 끼우므로
        // 안 막으면 남의 채널·조건이 통째로 사라진다.
        await testsApi.updateType(form.key, {
          ...payload,
          expected_revision: type?.revision ?? 0,
        })
      }
      onSaved()
    } catch (caught) {
      setError(caught instanceof Error ? caught : new Error('저장하지 못했습니다.'))
    } finally {
      setSaving(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      {/* **가장 빡빡한 모달이다.** 채널 한 줄에만 칸이 여섯이다 —
          키(128px) · 라벨(가변) · 값형(96) · 차원(96) · 단위(80) · 필수 · 삭제.
          768px(3xl)에서는 라벨 칸이 250px 남짓이라 「크로스헤드 변위」가 잘렸다.
          거기에 위쪽 기본 정보 3열과 파서 선택이 같은 폭을 나눠 쓴다.

          `max-w-6xl`(1152px)은 본문 폭(1600px)보다 좁다 — 모달이 화면을 통째로
          덮으면 뒤가 안 보여 어디서 열었는지 잃는다. */}
      <DialogContent className="sm:max-w-6xl">
        <DialogHeader>
          <DialogTitle>{creating ? '시험 종류 생성' : `${type?.label} 편집`}</DialogTitle>
          <DialogDescription>
            정의는 데이터입니다 — 배포 없이 추가·수정됩니다. 다만 파일을 실제로 읽는
            파서는 코드입니다.
          </DialogDescription>
        </DialogHeader>

        {locked && (
          <div className="rounded-md border border-amber-500/40 bg-amber-500/5 p-3 text-sm">
            <p className="flex items-center gap-1.5 font-medium text-amber-700 dark:text-amber-500">
              <Lock className="size-4" />이 종류로 등록된 시험이 {type?.run_count}건 있습니다
            </p>
            <p className="mt-1 text-xs text-amber-800 dark:text-amber-400">
              채널의 <b>키·단위·차원</b>은 바꿀 수 없고 채널을 지울 수도 없습니다. 저장된
              숫자는 그대로인데 뜻만 바뀌어, 화면 어디에도 티가 나지 않는 오류가 되기
              때문입니다. 라벨·필수여부·순서는 언제든 바꿀 수 있습니다.
            </p>
          </div>
        )}

        <ErrorNotice error={parsers.error ?? error} />

        <div className="space-y-1.5">
          <Label className="text-xs">등록 부서</Label>
          {creating ? (
            <>
              <RegisteringWorkspaceField value={owner} onChange={setOwner} />
              <p className="text-muted-foreground text-xs">
                <b>채널 이름은 전사에서 뜻이 같아야 합니다</b> — 이미 다른 종류가 쓰는
                이름을 다른 차원·단위로 정의하면 서버가 거절합니다. 곡선을 겹쳐 그릴 때
                축이 어긋나기 때문입니다.
              </p>
            </>
          ) : (
            <p className="text-sm">
              <b>{type?.owner_workspace_name ?? '부서 없음'}</b>
              <span className="text-muted-foreground">
                {' '}
                — 등록자 {type?.access?.registrant ?? '없음'} · 편집 부서{' '}
                {type?.access?.edit_workspace ?? '없음'}
              </span>
            </p>
          )}
        </div>

        <div className="grid grid-cols-3 gap-3">
          <div className="space-y-1.5">
            <Label htmlFor="key">키</Label>
            {/* **적어 둔 규칙을 칸이 스스로 지킨다.** 안내만 두었을 때 실제로
                막혔다 — `DMA` 를 넣으면 서버가 422 로 거절하는데, 사용자는 왜
                거절됐는지 알 수 없었다. 고를 수 없는 값은 애초에 못 넣게 한다. */}
            <Input
              id="key"
              value={form.key}
              disabled={!creating}
              placeholder="compression"
              onChange={(event) =>
                setForm((current) => ({ ...current, key: toChannelKey(event.target.value) }))
              }
            />
            <p className="text-muted-foreground text-xs">
              {creating ? '소문자·숫자·밑줄. 나중에 못 바꿉니다.' : '만든 뒤에는 못 바꿉니다.'}
            </p>
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="label">이름</Label>
            <Input
              id="label"
              value={form.label}
              placeholder="압축시험"
              onChange={(event) =>
                setForm((current) => ({ ...current, label: event.target.value }))
              }
            />
          </div>
          <div className="space-y-1.5">
            <Label htmlFor="abbr">약어</Label>
            <Input
              id="abbr"
              value={form.abbr}
              placeholder="COM"
              onChange={(event) =>
                // 약어는 이름에 들어가므로 영문·숫자만. 서버도 같은 규칙이다.
                setForm((current) => ({
                  ...current,
                  abbr: event.target.value.replace(/[^A-Za-z0-9]/g, ''),
                }))
              }
            />
            <p className="text-muted-foreground text-xs">시험 이름에 들어갑니다</p>
          </div>
        </div>

        <div className="space-y-1.5">
          <Label>파서</Label>
          <Select
            value={form.parser_key || 'none'}
            onValueChange={(value) =>
              setForm((current) => ({ ...current, parser_key: value === 'none' ? '' : value }))
            }
          >
            <SelectTrigger>
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="none">없음 — 파일을 읽지 못합니다</SelectItem>
              {(parsers.data ?? []).map((parser: Parser) => (
                <SelectItem key={parser.id} value={parser.id}>
                  {parser.label}
                  <span className="text-muted-foreground ml-2 font-mono text-xs">
                    {parser.extensions.join(' ')}
                  </span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          <p className="text-muted-foreground text-xs">
            <b>파서는 정의로 만들 수 없습니다 — 코드입니다.</b> 새 장비 형식을 읽으려면
            <code className="mx-1">matcore/parsers</code>에 플러그인을 더해야 합니다.
          </p>
        </div>

        {/* **두 목록이 같은 모달을 쓴다.** 각자 만들면 한쪽만 고쳐지는 날이 온다. */}
        <BulkRowsDialog
          kind={bulk ?? 'channel'}
          open={bulk !== null}
          taken={(bulk === 'condition' ? conditions : channels).map((row) => row.key)}
          onClose={() => setBulk(null)}
          onAdd={(added: ParsedRow[]) => {
            if (bulk === 'condition') {
              setConditions((current) => [
                ...current,
                ...added.map((row) => ({
                  key: row.key,
                  label: row.label,
                  value_type: row.value_type,
                  dimension: row.dimension,
                  si_unit: row.si_unit,
                  is_required: row.is_required,
                  canonical_key: null,
                  choices: '',
                  // **새 줄이다.** 잠금은 이미 저장돼 있던 줄에만 걸린다.
                  existing: false,
                })),
              ])
              return
            }
            setChannels((current) => [
              ...current,
              ...added.map((row) => ({
                key: row.key,
                label: row.label,
                dimension: row.dimension ?? 'length',
                si_unit: row.si_unit ?? '1',
                is_required: row.is_required,
                existing: false,
              })),
            ])
          }}
        />

        <RowEditor
          title="채널 (곡선의 열)"
          hint="파일에서 읽어 곡선으로 만들 열입니다. 저장은 SI 단위로 합니다."
          rows={channels}
          locked={locked}
          onAdd={() =>
            setChannels((current) => [
              ...current,
              {
                key: '',
                label: '',
                dimension: 'length',
                si_unit: 'm',
                is_required: true,
                existing: false,
              },
            ])
          }
          onRemove={(index) =>
            setChannels((current) => current.filter((_, position) => position !== index))
          }
          onChange={(index, change) =>
            setChannels((current) =>
              current.map((row, position) =>
                position === index ? { ...row, ...change } : row
              )
            )
          }
          onBulk={() => setBulk('channel')}
        />

        <ChannelCapabilities keys={channels.map((row) => row.key)} />

        <RowEditor
          title="조건 (입력 항목)"
          hint="업로드할 때 사람이 입력합니다. 단위가 있으면 화면이 실무 단위로 받아 서버가 환산합니다."
          rows={conditions}
          locked={locked}
          withValueType
          standardConditions={standardConditions.data ?? []}
          onAdd={() =>
            setConditions((current) => [
              ...current,
              {
                key: '',
                label: '',
                value_type: 'number',
                dimension: 'temperature',
                si_unit: 'K',
                is_required: false,
                canonical_key: null,
                choices: '',
                existing: false,
              },
            ])
          }
          onBulk={() => setBulk('condition')}
          onRemove={(index) =>
            setConditions((current) => current.filter((_, position) => position !== index))
          }
          onChange={(index, change) =>
            setConditions((current) =>
              current.map((row, position) =>
                position === index ? { ...row, ...change } : row
              )
            )
          }
        />

        <DialogFooter>
          <Button variant="ghost" onClick={onClose} disabled={saving}>
            취소
          </Button>
          <Button
            onClick={save}
            disabled={saving || !form.key || !form.label || !form.abbr || channels.length === 0}
          >
            저장
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

interface RowLike {
  key: string
  label: string
  dimension: string | null
  si_unit: string | null
  is_required: boolean
  value_type?: string
  canonical_key?: string | null
  choices?: string
  existing: boolean
}

/** 셀렉트는 빈 문자열을 못 담는다 — 「비움(서버가 짐작)」 을 이 값으로 나른다. */
const AUTO_CONDITION = '__auto__'

/**
 * **이 채널을 넣으면 무엇이 열리나.**
 *
 * 채널 이름은 자유롭게 지을 수 있는데 계산은 **정해진 이름**을 찾는다. 저장
 * 탄성률을 `E_prime` 이라고 적으면 DMA 단계와 Prony 묶음이 목록에서 **조용히
 * 사라진다** — 막히는 것이 아니라 안 보이는 것이라, 사람은 「이 기능이 없구나」 로
 * 읽고 우회한다. 실측(2026-08-31): 운영에 `dma_sweep` 이 없을 수 있다는 물음에서
 * 이 규칙이 어디에도 안 적혀 있다는 것이 드러났다.
 *
 * **목록을 화면이 적어 두지 않는다.** 서버가 레지스트리 선언을 그대로 준다 —
 * 계산을 더할 때 두 곳을 고쳐야 하면 한 곳을 빠뜨린다(D7).
 */
function ChannelCapabilities({ keys }: { keys: string[] }) {
  const [found, setFound] = useState<TestTypeCapability[]>([])

  useEffect(() => {
    let alive = true
    void testsApi
      .capabilities()
      .then((items) => {
        if (alive) setFound(items)
      })
      // **안내가 없어도 저장은 된다.** 여기서 실패했다고 편집을 막지 않는다.
      .catch(() => {
        if (alive) setFound([])
      })
    return () => {
      alive = false
    }
  }, [])

  const filled = keys.filter(Boolean)
  const tab = CAPABILITIES.find((one) => one.id === 'viscoelastic_tab')
  const rows = [
    ...(tab
      ? [{ id: tab.id, label: `${tab.label} (${tab.where})`, missing: missingFor(tab, filled) }]
      : []),
    ...found.map((one) => ({
      id: one.id,
      label: one.kind === 'grouping' ? `${one.label} (묶음)` : one.label,
      missing: one.requires_channels.filter(
        (group) => !group.some((name) => filled.includes(name))
      ),
    })),
  ]

  if (rows.length === 0) return null

  return (
    <div className="rounded-md border p-3">
      <p className="mb-1 text-xs font-medium">이 채널이면 무엇이 열리나</p>
      <p className="text-muted-foreground mb-2 text-xs">
        계산은 채널을 <b>이름으로</b> 찾습니다. 같은 것을 다른 이름으로 적으면 막히는
        것이 아니라 <b>목록에서 사라집니다</b> — 아래 이름을 그대로 쓰세요.
      </p>
      <div className="space-y-1">
        {rows.map((row) => (
          <div key={row.id} className="flex items-start gap-2 text-xs">
            <Badge
              variant={row.missing.length === 0 ? 'default' : 'outline'}
              className="mt-0.5 shrink-0 text-[10px]"
            >
              {row.missing.length === 0 ? '열림' : '안 열림'}
            </Badge>
            <div className="min-w-0">
              <p>{row.label}</p>
              {/* **무엇이 빠졌는지 이름으로 적는다.** 「조건을 만족하지 않습니다」 는
                  다음에 할 일을 알려 주지 않는다. */}
              {row.missing.length > 0 && (
                <p className="text-muted-foreground font-mono">
                  {row.missing.map((group) => group.join(' 또는 ')).join(', ')}
                </p>
              )}
            </div>
          </div>
        ))}
      </div>
    </div>
  )
}

/** 여러 개 넣기 모달을 어느 목록에 열었나. */
type BulkKind = 'channel' | 'condition' | null

function RowEditor({
  title,
  hint,
  rows,
  locked,
  withValueType,
  standardConditions,
  onAdd,
  onBulk,
  onRemove,
  onChange,
}: {
  title: string
  hint: string
  rows: RowLike[]
  locked: boolean
  withValueType?: boolean
  /** 조건 줄에만 — 어느 표준 조건인지 고르는 칸. 안 주면 안 그린다. */
  standardConditions?: StandardCondition[]
  onAdd: () => void
  /** 여러 개 넣기. 안 주면 그 단추를 안 그린다. */
  onBulk?: () => void
  onRemove: (index: number) => void
  onChange: (index: number, change: Record<string, unknown>) => void
}) {
  return (
    <section className="space-y-2">
      <div className="flex items-center justify-between">
        <div>
          <Label>{title}</Label>
          <p className="text-muted-foreground text-xs">{hint}</p>
        </div>
        <div className="flex gap-1">
          {/* **여러 개가 기본이 아니다.** 한두 개를 더할 때 모달을 여는 것은
              번거롭다. 다만 아홉 개를 하나씩 만들게 두지도 않는다. */}
          {onBulk && (
            <Button size="sm" variant="outline" onClick={onBulk}>
              <Rows3 className="size-3.5" />
              여러 개 입력
            </Button>
          )}
          <Button size="sm" variant="secondary" onClick={onAdd}>
            <Plus className="size-3.5" />
            추가
          </Button>
        </div>
      </div>

      {rows.length === 0 && (
        <p className="text-muted-foreground rounded-md border py-3 text-center text-xs">
          없습니다.
        </p>
      )}

      {rows.map((row, index) => {
        // 데이터가 있어도 **새로 더한 줄은 자유롭다** — 기존 데이터의 해석을
        // 바꾸지 않기 때문이다.
        const frozen = locked && row.existing
        return (
          <div key={index} className="flex items-end gap-2 rounded-md border p-2">
            <div className="w-32 space-y-1">
              <Label className="text-muted-foreground text-xs">
                키 {frozen && <Lock className="inline size-3" />}
              </Label>
              <Input
                className="h-8 font-mono text-xs"
                value={row.key}
                disabled={frozen}
                placeholder="force"
                onChange={(event) => onChange(index, { key: toChannelKey(event.target.value) })}
              />
            </div>
            {/* **이름은 고정, 차원이 남는 폭을 가져간다.** 전에는 이름이
                `flex-1` 이라 모달을 넓힐수록 이름 칸만 커지고 차원은 128px 에
                묶여 있었다 — 차원 값은 `angular_frequency` 처럼 17자까지 간다. */}
            <div className="w-48 space-y-1">
              <Label className="text-muted-foreground text-xs">이름</Label>
              <Input
                className="h-8"
                value={row.label}
                placeholder="하중"
                onChange={(event) => onChange(index, { label: event.target.value })}
              />
            </div>

            {withValueType && (
              <div className="w-24 space-y-1">
                <Label className="text-muted-foreground text-xs">종류</Label>
                <Select
                  value={row.value_type ?? 'number'}
                  onValueChange={(value) => onChange(index, { value_type: value })}
                >
                  <SelectTrigger className="h-8">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    {VALUE_TYPES.map((item) => (
                      <SelectItem key={item.value} value={item.value}>
                        {item.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}

            {withValueType && row.value_type === 'choice' && (
              <div className="w-48 space-y-1">
                <Label className="text-muted-foreground text-xs">보기 (쉼표로)</Label>
                {/* **보기가 없으면 어떤 값도 못 받는다** — 서버가 저장을 거절한다. */}
                <Input
                  className="h-8"
                  value={row.choices ?? ''}
                  placeholder="인장, 압축, 전단"
                  aria-label={`${row.key || '조건'} 보기`}
                  onChange={(event) => onChange(index, { choices: event.target.value })}
                />
              </div>
            )}

            {standardConditions && row.value_type === 'number' && (
              <div className="w-36 space-y-1">
                <Label className="text-muted-foreground text-xs">표준 조건</Label>
                {/* **값 검색이 이 키로 거른다.** 부서마다 `temp`·`temperature` 로 갈려 적어도
                    여기서 한 키로 모인다. 비우면 서버가 이름으로 짐작한다. */}
                <Select
                  value={row.canonical_key ?? AUTO_CONDITION}
                  onValueChange={(value) =>
                    onChange(index, { canonical_key: value === AUTO_CONDITION ? null : value })
                  }
                >
                  <SelectTrigger className="h-8" aria-label={`${row.key || '조건'} 표준 조건`}>
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={AUTO_CONDITION}>(이름으로 짐작)</SelectItem>
                    {standardConditions.map((item) => (
                      <SelectItem key={item.key} value={item.key}>
                        {item.label} · {item.si_unit}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            )}

            <div className="flex-1 space-y-1">
              <Label className="text-muted-foreground text-xs">
                차원 {frozen && <Lock className="inline size-3" />}
              </Label>
              <Select
                value={row.dimension ?? 'length'}
                disabled={frozen}
                onValueChange={(value) =>
                  // 차원이 정해지면 저장 단위도 정해진다 — 따로 고를 것이 없다.
                  onChange(index, {
                    dimension: value,
                    si_unit: SI_BY_DIMENSION[value] ?? '1',
                  })
                }
              >
                <SelectTrigger className="h-8">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {DIMENSIONS.map((dimension) => (
                    <SelectItem key={dimension} value={dimension}>
                      {dimension}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>

            {/* 저장 단위는 **고르는 것이 아니다.** 값은 언제나 그 차원의 정본 SI 로
                저장된다. 고를 수 있게 두면 정의에 `MPa` 라고 적었는데 저장된 숫자는
                Pa 인 상태가 만들어지고, 화면·계산이 10⁶ 배 틀린다 — 숫자가 멀쩡해
                보여 티가 나지 않는다. 서버도 이것을 거절한다.
                사람이 보는 단위는 아래 '표시' 열이 따로 정한다. */}
            <div className="w-24 space-y-1">
              <Label className="text-muted-foreground text-xs">저장 단위</Label>
              <div className="bg-muted flex h-8 items-center rounded-md px-2 font-mono text-xs">
                {SI_BY_DIMENSION[row.dimension ?? ''] ?? '1'}
              </div>
            </div>

            <div className="w-20 space-y-1">
              <Label className="text-muted-foreground text-xs">표시</Label>
              <div className="flex h-8 items-center px-2 font-mono text-xs">
                {display(row.si_unit, row.dimension).unit || '—'}
              </div>
            </div>

            <label className="flex h-8 items-center gap-1 text-xs">
              <input
                type="checkbox"
                checked={row.is_required}
                onChange={(event) => onChange(index, { is_required: event.target.checked })}
              />
              필수
            </label>

            <Button
              size="sm"
              variant="ghost"
              disabled={frozen}
              title={frozen ? '등록된 시험이 있어 지울 수 없습니다' : '삭제'}
              onClick={() => onRemove(index)}
            >
              <Trash2 className="size-3.5" />
            </Button>
            {!row.existing && <Badge variant="outline">새로</Badge>}
          </div>
        )
      })}
    </section>
  )
}
