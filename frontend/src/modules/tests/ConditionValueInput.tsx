/**
 * 시험 조건 칸 하나의 입력 — **칸의 종류에 맞는 상자를 고른다.**
 *
 * 예/아니오를 글자 상자로 받던 때 「아니오」 라고 적은 조건이 서버의 `bool()` 에서 참으로
 * 저장됐다(2026-12-22, 기능 점검 A3). 선택 · 예/아니오는 고르게 해 적을 수 있는 값을 정의
 * 안으로 묶는다. 서버도 이제 모르는 표기를 거절한다.
 */

import type { TestConditionField } from '@/modules/tests/api'
import { Input } from '@/shared/components/ui/input'

/** 예/아니오 칸의 선택지 — 값은 서버가 아는 표기(`true` · `false`)다. */
const BOOLEAN_OPTIONS = [
  { value: 'true', label: '예' },
  { value: 'false', label: '아니오' },
]

interface Props {
  id: string
  field: Pick<TestConditionField, 'value_type' | 'choices'>
  value: string
  onChange: (value: string) => void
}

export function ConditionValueInput({ id, field, value, onChange }: Props) {
  if (field.value_type === 'choice' || field.value_type === 'boolean') {
    const options =
      field.value_type === 'boolean'
        ? BOOLEAN_OPTIONS
        : (field.choices ?? []).map((one) => ({ value: one, label: one }))
    return (
      <select
        id={id}
        className="border-input bg-background h-9 w-full rounded-md border px-2 text-sm"
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        <option value="">—</option>
        {options.map((one) => (
          <option key={one.value} value={one.value}>
            {one.label}
          </option>
        ))}
      </select>
    )
  }
  return (
    <Input
      id={id}
      type={field.value_type === 'number' ? 'number' : 'text'}
      step="any"
      value={value}
      onChange={(event) => onChange(event.target.value)}
    />
  )
}
