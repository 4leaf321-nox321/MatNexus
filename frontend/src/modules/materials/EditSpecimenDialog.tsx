/**
 * 시편 치수 고치기.
 *
 * **넣을 자리가 없었다.** '시편 추가' 와 '시험 등록' 에서는 치수를 넣을 수
 * 있는데, 만들고 난 뒤에는 고칠 길이 없었다. 일괄 등록은 시편을 방향만 주고
 * 만들므로 **치수가 빈 시편이 무더기로 생긴다** — 그 상태로는 처리가 첫 단계
 * (하중÷단면적)에서 막힌다.
 *
 * ## 칸을 화면에 박지 않는다
 *
 * 전에는 두께·폭·게이지 세 칸이 여기 적혀 있었다. 그래서 **환봉 시편은 직경을
 * 적을 자리가 아예 없었다** — `specimens` 테이블에도 직경 컬럼이 없었다. 같은
 * 인장 시험인데 평판은 폭·두께를 갖고 환봉은 직경을 갖는다.
 *
 * 이제 **규격이 칸을 정한다**(ADR 0010). 이 화면은 규격이 준 칸을 그린다 —
 * 환봉 규격을 고르면 직경 칸이 나온다.
 *
 * ## 규격값은 흐리게, 잰 값은 진하게
 *
 * 빈 칸의 흐린 숫자가 규격의 공칭이다. 그대로 두면 그 값이 쓰이고, 재서 넣으면
 * 그 값이 이긴다. **합쳐서 하나로 보여 주면 사람은 전부 실측으로 읽는다.**
 *
 * 방향과 번호는 여기서 안 바꾼다. 그 둘이 시편 이름을 만들고, 이름은 시험까지
 * 따라 내려간다(ADR 0004). 잘못 만들었으면 지우고 다시 만드는 편이 낫다 —
 * 시험이 달린 시편은 서버가 삭제를 막는다.
 *
 * 장비 파일이 치수를 갖고 있으면 손으로 넣지 않아도 된다. 시험 상세의 '처리'
 * 탭이나 일괄 등록 화면에서 **파일 값으로 채우기**를 쓰는 쪽이 빠르고 정확하다.
 */

import { useEffect, useState } from 'react'
import type { FormEvent } from 'react'

import { ORIENTATIONS, materialsApi } from '@/modules/materials/api'
import { VocabularyField } from '@/modules/vocabulary/VocabularyField'
import type { Specimen, SpecimenSize, SpecimenSizes } from '@/modules/materials/api'
import { ApiError } from '@/shared/api/client'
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
  display,
  formatScalar,
  fromDisplay,
  toDisplay,
  unreadableMessage,
  unreadableNumbers,
} from '@/shared/units'

interface Props {
  specimen: Specimen
  open: boolean
  onClose: () => void
  onSaved: () => void
}

/** SI 숫자를 화면 단위 문자열로. 빈 값은 빈 칸이다 — 0 이 아니다. */
function shownValue(value: number | null | undefined, field: SpecimenSize): string {
  if (value == null) return ''
  return String(Number(toDisplay(value, field.si_unit, field.dimension).toPrecision(10)))
}

/**
 * 비워 두면 쓰일 값 — **어디서 오는지 함께 적는다.**
 *
 * 판재는 규격이 두께를 안 정한다(그건 소재 쪽 값이다). 그래서 두께 칸은 공칭이
 * 늘 비어 있었고, 사람은 재료에 `0.8t` 라고 적어 두고도 「두께 없음」 으로
 * 막혔다(2026-09-11 VOC).
 */
function placeholderOf(field: SpecimenSize): string {
  if (field.nominal != null) return `규격 ${shownValue(field.nominal, field)}`
  if (field.from_material != null) return `재료 ${shownValue(field.from_material, field)}`
  return ''
}

/** 출처끼리의 배수. 1000배가 「1.00e+3배」 로 찍히지 않게 100배부터는 정수로 적는다. */
function ratioText(ratio: number): string {
  return ratio >= 100 ? String(Math.round(ratio)) : ratio.toPrecision(3)
}

/** 저장한 순간의 입력 — 그 뒤에 고쳤는지 보려고 든다. */
interface SavedInputs {
  orientation: string
  standard: string
  note: string
  measured: Record<string, string>
}

export function EditSpecimenDialog({ specimen, open, onClose, onSaved }: Props) {
  const [standard, setStandard] = useState(specimen.standard ?? '')
  const [note, setNote] = useState(specimen.note ?? '')
  /** 방향. **바꾸면 이름과 번호가 다시 매겨진다** — 저장 전에 그렇게 말한다. */
  const [orientation, setOrientation] = useState(specimen.orientation)
  const [sizes, setSizes] = useState<SpecimenSizes | null>(null)
  /** 치수를 못 읽었다 — 그러면 치수는 저장하지 않는다. */
  const [unread, setUnread] = useState(false)
  /** 잰 값만 들고 있다. 문자열인 이유는 `Number('0.')` 이 소수점을 지우기 때문. */
  const [measured, setMeasured] = useState<Record<string, string>>({})
  const [busy, setBusy] = useState(false)
  const [failure, setFailure] = useState<string | null>(null)
  /**
   * 저장은 됐는데 단위를 확인할 것이 있다(2026-11-14) — 창을 닫지 않고 그 경고를 바로 보인다.
   * 닫을 때 저장된 것으로 알린다(`onSaved`). **저장한 입력을 든다** — 그 뒤에 더 고치면
   * 「저장했습니다」 는 거짓이 되고, 「저장하면 …」 안내는 이미 저장한 것을 두고 또 말한다.
   */
  const [savedAs, setSavedAs] = useState<SavedInputs | null>(null)
  const savedWithWarning = savedAs !== null

  useEffect(() => {
    if (!open) return
    setStandard(specimen.standard ?? '')
    setNote(specimen.note ?? '')
    setOrientation(specimen.orientation)
    setFailure(null)
    setSavedAs(null)
    // **앞에 연 시편의 칸을 들고 있지 않는다**(2026-10-04) — 새 값이 오기 전에 저장하면
    // 앞 시편의 잰 값이 이 시편에 통째로 들어간다.
    setSizes(null)
    setMeasured({})
    setUnread(false)
    let alive = true
    materialsApi
      .dimensions(specimen.id)
      .then((loaded) => {
        if (!alive) return
        setSizes(loaded)
        setMeasured(
          Object.fromEntries(
            loaded.fields.map((field) => [field.key, shownValue(field.measured, field)])
          )
        )
      })
      .catch((error: unknown) => {
        if (!alive) return
        setUnread(true)
        setFailure(error instanceof ApiError ? error.message : '치수를 읽지 못했습니다.')
      })
    return () => {
      alive = false
    }
  }, [open, specimen])

  async function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    // **숫자로 못 읽는 치수가 있으면 아무것도 보내지 않는다**(2026-11-28). 전에는 그 칸만 빠진
    // 채 잰 치수를 통째로 갈아 끼워, 그 치수가 오류 없이 지워지고 공칭으로 돌아갔다.
    const unreadable = unreadableNumbers(
      (sizes?.fields ?? []).map((field) => [field.label, measured[field.key] ?? ''])
    )
    if (unreadable.length > 0) {
      setFailure(unreadableMessage(unreadable))
      return
    }
    setBusy(true)
    setFailure(null)
    try {
      // **규격을 먼저 저장한다.** 칸을 정하는 쪽이 규격이라 순서가 있다 —
      // 새 규격의 칸은 다음 열 때 나온다.
      await materialsApi.updateSpecimen(specimen.id, {
        standard: standard === '' ? null : standard,
        note: note === '' ? null : note,
        orientation,
      })

      // **치수를 못 읽었으면 치수는 안 보낸다**(2026-10-04). 서버는 잰 값을 통째로 갈아
      // 끼운다 — 읽기 전이나 읽기에 실패한 채 `{}` 를 보내면 그 시편의 잰 치수가 전부
      // 지워졌다. 규격 · 메모 · 방향은 그대로 저장된다.
      if (sizes) {
        const values: Record<string, number> = {}
        for (const field of sizes.fields) {
          const text = (measured[field.key] ?? '').trim()
          if (text === '') continue // 빈 칸은 "안 쟀다" — 규격의 공칭이 쓰인다
          const value = fromDisplay(Number(text), field.si_unit, field.dimension)
          if (Number.isFinite(value)) values[field.key] = value
        }
        const saved = await materialsApi.saveDimensions(specimen.id, values)
        // **자릿수가 다른 치수가 있으면 닫지 않는다**(2026-11-14, VOC 41c) — 두께 30 µm 를 넣고
        // 저장하면 창이 그대로 닫혀, 경고는 창을 다시 열어야 보였다.
        if ((saved.warnings ?? []).some((one) => one.kind === 'magnitude')) {
          // 칸은 서버가 돌려준 것으로 맞춘다 — 규격을 바꿨으면 칸이 새 규격의 것이다.
          const shown = Object.fromEntries(
            saved.fields.map((field) => [field.key, shownValue(field.measured, field)])
          )
          setSizes(saved)
          setMeasured(shown)
          setSavedAs({ orientation, standard, note, measured: shown })
          return
        }
      }
      onSaved()
    } catch (error) {
      setFailure(error instanceof ApiError ? error.message : '저장하지 못했습니다.')
    } finally {
      setBusy(false)
    }
  }

  const fields = sizes?.fields ?? []
  // 「저장하면 …」 은 **마지막으로 저장한 것**과 견준다 — 창을 닫기 전까지 `specimen` 은 옛 값이다.
  const baseOrientation = savedAs?.orientation ?? specimen.orientation
  const baseStandard = savedAs?.standard ?? specimen.standard ?? ''
  const changedStandard = sizes !== null && standard !== baseStandard
  const justSaved =
    savedAs !== null &&
    savedAs.orientation === orientation &&
    savedAs.standard === standard &&
    savedAs.note === note &&
    fields.every((field) => (measured[field.key] ?? '') === (savedAs.measured[field.key] ?? ''))

  return (
    <Dialog
      open={open}
      onOpenChange={(next) => !next && (savedWithWarning ? onSaved() : onClose())}
    >
      <DialogContent className="sm:max-w-2xl">
        <DialogHeader>
          <DialogTitle>시편 수정</DialogTitle>
          <DialogDescription className="font-mono text-xs">
            {specimen.record_name}
          </DialogDescription>
        </DialogHeader>

        <form onSubmit={submit} className="space-y-3">
          {/* **전에는 못 바꿨다.** 뱃지로 보여 주기만 했고 서버도 안 받았다 —
              잘못 고른 것을 되돌리려면 지우고 다시 만드는 수밖에 없었고, 그러면
              그 시편의 시험이 함께 사라진다(실사용에서 나왔다). */}
          <div className="space-y-1.5">
            <Label>방향</Label>
            <div className="flex gap-2">
              {ORIENTATIONS.map((value) => (
                <Button
                  key={value}
                  type="button"
                  size="sm"
                  variant={orientation === value ? 'default' : 'outline'}
                  onClick={() => setOrientation(value)}
                >
                  {value}
                </Button>
              ))}
            </div>
            {/* **저장 전에 말한다.** 방향만 골랐는데 번호까지 달라지는 것은
                사람이 예상 못 하는 일이다. */}
            {orientation !== baseOrientation && (
              <p className="text-xs text-amber-700 dark:text-amber-500">
                저장하면 <b>이름과 번호가 다시 매겨집니다</b> — 번호는 {orientation}{' '}
                에서 새로 받고, 이 시편의 <b>시험 이름도 함께</b> 바뀝니다.
              </p>
            )}
          </div>

          <VocabularyField
            slug="specimen_standard"
            label="시편 규격"
            value={standard}
            onChange={setStandard}
          />

          {/* **규격이 칸을 정한다.** 바꾸면 칸도 바뀌는데, 그건 저장한 뒤라야
              안다 — 미리 그리면 아직 저장 안 된 규격의 칸을 채우게 된다. */}
          {changedStandard && (
            <p className="text-muted-foreground text-xs">
              규격을 바꿨습니다. <b>저장하면 치수 칸이 새 규격의 것으로 바뀝니다.</b>
            </p>
          )}

          {sizes === null ? (
            // 읽기 전 · 읽기 실패. 「칸이 없다」 고 말하면 거짓이다 — 저장해도 치수는 그대로 둔다.
            <p className="text-muted-foreground rounded-md border p-3 text-xs">
              {unread ? '치수를 못 읽었습니다. 저장해도 잰 치수는 그대로 둡니다.' : '치수를 읽는 중입니다…'}
            </p>
          ) : fields.length === 0 ? (
            <p className="text-muted-foreground rounded-md border p-3 text-xs">
              이 시편에는 치수 칸이 없습니다. <b>규격이 칸을 정합니다</b> — 규격을 고르거나,
              온톨로지 편집 &gt; 시편 규격에서 그 규격의 치수 칸을 먼저 만드세요.
            </p>
          ) : (
            <div className="space-y-2">
              {fields.map((field) => {
                const unit = display(field.si_unit, field.dimension).unit
                return (
                  <div key={field.key} className="grid grid-cols-[9rem_1fr] items-start gap-2">
                    <Label htmlFor={`sp-${field.key}`} className="pt-1.5 text-xs">
                      {field.label}
                      {unit && <span className="text-muted-foreground ml-1">({unit})</span>}
                    </Label>
                    <div>
                      <Input
                        id={`sp-${field.key}`}
                        inputMode="decimal"
                        className="h-8"
                        // 흐린 숫자가 **비워 두면 쓰일 값**이다. 규격이 정한
                        // 공칭이 먼저이고, 없으면 재료의 스펙 두께다 — 어느
                        // 쪽인지 함께 적는다. 그냥 숫자만 보이면 사람은 그것을
                        // 이미 잰 값으로 읽는다.
                        placeholder={placeholderOf(field)}
                        value={measured[field.key] ?? ''}
                        onChange={(event) =>
                          setMeasured((current) => ({
                            ...current,
                            [field.key]: event.target.value,
                          }))
                        }
                      />
                      {field.help && (
                        <p className="text-muted-foreground mt-0.5 text-xs">{field.help}</p>
                      )}
                    </div>
                  </div>
                )
              })}
            </div>
          )}

          {/* **어긴 채로 쟀다는 것이 보여야 한다.** 막지는 않는다 — 규격이
              권장값을 주는데 장비가 못 맞추는 일이 실제로 있다(ISO 6721-4 는
              클램프 간 50~100 mm 를 권하는데 어느 DMA 장비도 그 값을 못 준다).
              막으면 실제로 잰 데이터를 못 넣고, 사람은 시스템 밖에서 일한다. */}
          {/* **단위를 잘못 넣은 것 같다**(2026-11-14, VOC 41c) — 규격 비율과 다른 일이라 다른
              말로 보인다. 비율 경고 상자에 섞이면 「보고서에 적으라」 로 읽혔다. */}
          {(sizes?.warnings ?? []).some((one) => one.kind === 'magnitude') && (
            <div className="border-destructive/40 bg-destructive/5 rounded-md border p-2.5 text-xs">
              <b>
                {justSaved ? '저장했습니다 — ' : ''}단위를 확인하세요. 같은 치수가 출처마다
                자릿수가 다릅니다.
              </b>
              {(sizes?.warnings ?? [])
                .filter((one) => one.kind === 'magnitude')
                .map((warning, index) => (
                  <p key={index} className="mt-1">
                    {warning.condition} — <b>{ratioText(warning.actual)}배</b> 차이
                    {warning.help && <span className="text-muted-foreground"> · {warning.help}</span>}
                  </p>
                ))}
            </div>
          )}
          {(sizes?.warnings ?? []).some((one) => one.kind !== 'magnitude') && (
            <div className="rounded-md border border-amber-500/40 bg-amber-500/5 p-2.5 text-xs">
              <b>규격이 요구하는 비율을 벗어났습니다.</b> 저장은 됩니다 — 다만 이 조건을
              어긴 채로 쟀다는 것을 시험 보고서에 함께 적어야 재현이 됩니다.
              {(sizes?.warnings ?? [])
                .filter((one) => one.kind !== 'magnitude')
                .map((warning, index) => (
                  <p key={index} className="mt-1">
                    {warning.condition} — 지금 <b>{warning.actual.toPrecision(3)}</b>
                    {warning.help && <span className="text-muted-foreground"> · {warning.help}</span>}
                  </p>
                ))}
            </div>
          )}

          {/* **단면적이 왜 안 나오는지 여기서 말한다.** 처리 화면에서 만나면
              사람은 어디를 채워야 하는지 모른 채 되돌아온다. */}
          {sizes && (
            <p
              className={
                sizes.area == null ? 'text-destructive text-xs' : 'text-muted-foreground text-xs'
              }
            >
              {sizes.area == null ? (
                (sizes.area_problem ?? '단면적을 낼 수 없습니다.')
              ) : (
                <>
                  {/* 환산도 단위 기호도 표에서 읽는다 — `× 1e6` 과 `mm²` 를
                      손으로 적으면 표 바깥에 정본이 하나 더 생긴다. */}
                  단면적 <b>{formatScalar(sizes.area, 'm2')}</b>
                  {sizes.cross_section_label && ` · ${sizes.cross_section_label}`} — 하중을 이 값으로
                  나눠 응력을 만듭니다.
                </>
              )}
            </p>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="sp-note">메모</Label>
            <Input
              id="sp-note"
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </div>

          {failure && <p className="text-destructive text-sm">{failure}</p>}

          <DialogFooter>
            <Button
              type="button"
              variant="ghost"
              onClick={savedWithWarning ? onSaved : onClose}
              disabled={busy}
            >
              {savedWithWarning ? '닫기' : '취소'}
            </Button>
            <Button type="submit" disabled={busy}>
              저장
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
