/**
 * 시험 고치기 — **저장된 SI 를 화면 단위로 보여 주고, 화면 단위와 함께 돌려보낸다.**
 *
 * 값만 갈아 끼우는 편집이 6만 배 사고의 자리였다(업로드에서 실제로 났다). 편집도
 * 등록과 같은 규칙 — 조건은 단위를 붙여 보낸다.
 */

import { render, screen, waitFor } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { EditRunDialog } from '@/modules/tests/EditRunDialog'
import type { TestRunDetail, TestType } from '@/modules/tests/api'

const update = vi.fn()
const replaceSource = vi.fn()

vi.mock('@/modules/tests/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/modules/tests/api')>()),
  testsApi: {
    update: (...args: unknown[]) => update(...args),
    replaceSource: (...args: unknown[]) => replaceSource(...args),
  },
}))
vi.mock('@/modules/vocabulary/VocabularyField', () => ({
  VocabularyField: ({ label, value }: { label: string; value: string }) => (
    <label>
      {label}
      <input readOnly aria-label={label} value={value} />
    </label>
  ),
}))

const TYPE = {
  key: 'tensile',
  label: '인장',
  conditions: [
    {
      key: 'speed_elastic',
      label: '탄성 구간 속도',
      value_type: 'number',
      dimension: 'velocity',
      si_unit: 'm/s',
      choices: null,
      is_required: false,
    },
    {
      key: 'clamp',
      label: '지그',
      value_type: 'text',
      dimension: null,
      si_unit: null,
      choices: null,
      is_required: false,
    },
  ],
} as unknown as TestType

const RUN = {
  id: 'r1',
  record_name: 'SECC_-_1.0__01__MD_01__TEN_01',
  conditions: { speed_elastic: 10 / 60000 },
  tested_at: null,
  operator: '김시험',
  instrument: null,
  division: null,
  note: null,
  source_filename: 'a.tra',
  source_history: [],
  result_count: 2,
} as unknown as TestRunDetail

beforeEach(() => {
  update.mockReset()
  update.mockResolvedValue(RUN)
  replaceSource.mockReset()
  replaceSource.mockResolvedValue({ status: 'queued', message: '바꿨습니다', stale_results: 2 })
})

describe('EditRunDialog', () => {
  it('저장된 m/s 를 mm/min 으로 보여 주고, 고친 값을 단위와 함께 보낸다', async () => {
    const user = userEvent.setup()
    const onDone = vi.fn()
    render(<EditRunDialog run={RUN} testType={TYPE} onClose={vi.fn()} onDone={onDone} />)

    const speed = screen.getByLabelText(/탄성 구간 속도 \(mm\/min\)/)
    expect(speed).toHaveValue(10)
    await user.clear(speed)
    await user.type(speed, '5')
    await user.type(screen.getByLabelText('지그'), '3 Point Bending Clamp')
    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(update).toHaveBeenCalled())
    const [id, payload] = update.mock.calls[0] as [string, Record<string, unknown>]
    expect(id).toBe('r1')
    expect(payload).toMatchObject({
      operator: '김시험',
      conditions: { speed_elastic: 5, clamp: '3 Point Bending Clamp' },
      condition_units: { speed_elastic: 'mm/min' },
    })
    expect(onDone).toHaveBeenCalled()
  })

  it('예/아니오 조건은 골라서 고친다 — 글자로 적은 「아니오」 가 참이 되던 자리(A3)', async () => {
    const user = userEvent.setup()
    const notched = {
      ...TYPE,
      conditions: [
        {
          key: 'notched',
          label: '노치',
          value_type: 'boolean',
          dimension: null,
          si_unit: null,
          choices: null,
          is_required: false,
        },
      ],
    } as unknown as TestType
    const run = { ...RUN, conditions: { notched: true } } as unknown as TestRunDetail
    render(<EditRunDialog run={run} testType={notched} onClose={vi.fn()} onDone={vi.fn()} />)

    const box = screen.getByLabelText('노치')
    expect(box).toHaveDisplayValue('예')
    await user.selectOptions(box, '아니오')
    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(update).toHaveBeenCalled())
    const [, payload] = update.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.conditions).toEqual({ notched: 'false' })
  })

  it('곡선 출처를 고쳐 보낸다', async () => {
    const user = userEvent.setup()
    render(<EditRunDialog run={RUN} testType={TYPE} onClose={vi.fn()} onDone={vi.fn()} />)
    await user.click(screen.getByRole('combobox', { name: '곡선 출처' }))
    await user.click(screen.getByRole('option', { name: '그림에서 읽음(디지타이즈)' }))
    await user.click(screen.getByRole('button', { name: '저장' }))
    await waitFor(() => expect(update).toHaveBeenCalled())
    const [, payload] = update.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.curve_origin).toBe('digitized')
  })

  it('원본을 바꾸면 옛 결과가 옛 원본의 것이 된다고 먼저 말한다', async () => {
    render(<EditRunDialog run={RUN} testType={TYPE} onClose={vi.fn()} onDone={vi.fn()} />)
    expect(screen.getByText(/처리 결과 2건은 옛 원본의 것이 됩니다/)).toBeInTheDocument()
    expect(screen.getByRole('button', { name: /원본 교체 후 다시 읽기/ })).toBeDisabled()
  })

  it('시험종류가 늦게 와도 저장된 조건으로 채운다 — 빈 조건을 보내 지우지 않는다', async () => {
    // 전에는 연 순간 한 번만 채워서, 정의가 늦게 오면 조건 칸이 빈 채로 섰고 그대로 저장하면
    // `conditions: {}` 가 가서 이 시험의 조건이 전부 지워졌다(2026-10-04).
    const user = userEvent.setup()
    const { rerender } = render(
      <EditRunDialog run={RUN} testType={null} onClose={vi.fn()} onDone={vi.fn()} />
    )
    rerender(<EditRunDialog run={RUN} testType={TYPE} onClose={vi.fn()} onDone={vi.fn()} />)

    const speed = await screen.findByLabelText(/탄성 구간 속도 \(mm\/min\)/)
    await waitFor(() => expect(speed).toHaveValue(10))
    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(update).toHaveBeenCalled())
    const [, payload] = update.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.conditions).toEqual({ speed_elastic: 10 })
  })

  it('시험종류를 못 읽었으면 조건은 안 보낸다 — 안 보낸 것은 그대로다', async () => {
    const user = userEvent.setup()
    render(<EditRunDialog run={RUN} testType={null} onClose={vi.fn()} onDone={vi.fn()} />)
    await user.type(screen.getByLabelText('시험자'), '2')
    await user.click(screen.getByRole('button', { name: '저장' }))

    await waitFor(() => expect(update).toHaveBeenCalled())
    const [, payload] = update.mock.calls[0] as [string, Record<string, unknown>]
    expect(payload.conditions).toBeNull()
  })
})
