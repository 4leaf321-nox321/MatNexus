/**
 * 장비가 만든 마스터커브 가져오기.
 *
 * **마스터커브만 내보낸 파일도 쓸 수 있어야 한다.** TA TRIOS 같은 장비는 시간-온도
 * 중첩을 제 소프트웨어에서 하고 마스터커브를 함께 내보낸다. 장비 파일 정의가 그
 * 표를 읽어 두기는 해도 `MasterCurve` 행이 아니어서, 그런 파일은 Prony 도 글로벌
 * 피팅도 못 썼다(2026-08-30).
 *
 * 여기서 보는 것은 **조용히 틀릴 수 있는 것들**이다 — 기준 온도를 짐작해 채우거나,
 * 못 쓰는 표를 고르게 두거나, °C 를 K 자리에 그대로 보내는 것.
 */

import { act, render, screen, waitFor, within } from '@testing-library/react'
import { axisLabel } from '@/shared/units'
import userEvent from '@testing-library/user-event'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import { ViscoelasticPanel } from '@/modules/viscoelastic/ViscoelasticPanel'

const sweeps = vi.fn()
const masterCurves = vi.fn()
const importableCurves = vi.fn()
const importMasterCurve = vi.fn()
const points = vi.fn()
const pronyFits = vi.fn()
const setPrimary = vi.fn()
const unsetPrimary = vi.fn()
const removeMasterCurve = vi.fn()
const removePronyFit = vi.fn()
const createMasterCurve = vi.fn()

/** 겹쳐 놓은 마스터커브 하나. 상세 화면(곡선·이동인자·Prony)을 그리게 한다. */
const CURVE = {
  id: 'curve-1',
  test_run_id: 'run-1',
  reference_temperature_k: 293.15,
  method: 'wlf',
  parameters: { c1: 12.3, c2: 90.1 },
  shifts: [
    {
      temperature_k: 253.15,
      log10_a_t: 2.5,
      observed_log10_a_t: 2.4,
      residual: 0.1,
      source: 'wlf',
    },
  ],
  notes: [],
  is_primary: true,
  point_count: 2,
  minimum_frequency_hz: 0.01,
  maximum_frequency_hz: 100,
  source_curve_keys: [],
  created_at: '2026-08-30T00:00:00Z',
}

vi.mock('@/modules/viscoelastic/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/modules/viscoelastic/api')>()),
  viscoelasticApi: {
    sweeps: (...args: unknown[]) => sweeps(...args),
    masterCurves: (...args: unknown[]) => masterCurves(...args),
    importableCurves: (...args: unknown[]) => importableCurves(...args),
    importMasterCurve: (...args: unknown[]) => importMasterCurve(...args),
    points: (...args: unknown[]) => points(...args),
    pronyFits: (...args: unknown[]) => pronyFits(...args),
    setPrimary: (...args: unknown[]) => setPrimary(...args),
    unsetPrimary: (...args: unknown[]) => unsetPrimary(...args),
    removeMasterCurve: (...args: unknown[]) => removeMasterCurve(...args),
    removePronyFit: (...args: unknown[]) => removePronyFit(...args),
    createMasterCurve: (...args: unknown[]) => createMasterCurve(...args),
    modulusTables: () => Promise.resolve([]),
  },
}))

const MASTER = {
  curve_key: 'tts_master_curve_20_0_c',
  label: 'TTS - master curve (20.0 °C)',
  row_count: 7,
  channels: ['frequency', 'storage_modulus'],
  usable: true,
  note: null,
}

const SHIFTS = {
  curve_key: 'tts_shift_factors',
  label: 'TTS - shift factors',
  row_count: 6,
  channels: ['temperature', 'at_x_variable'],
  usable: false,
  note: '주파수 · 저장 탄성률 열이 없습니다. 있는 열: temperature, at_x_variable',
}

function show() {
  render(<ViscoelasticPanel testRunId="run-1" />)
}

/** 가져오기 블록. 겹치기 쪽 버튼과 헷갈리지 않게 그 안에서만 찾는다. */
function block() {
  return within(screen.getByLabelText('장비가 만든 마스터커브'))
}

beforeEach(() => {
  vi.clearAllMocks()
  sweeps.mockResolvedValue({ items: [], warnings: [] })
  masterCurves.mockResolvedValue([])
  importableCurves.mockResolvedValue([MASTER, SHIFTS])
  importMasterCurve.mockResolvedValue({ id: 'made-1', method: 'imported' })
  points.mockResolvedValue({ frequency: [0.01, 100], storage_modulus: [1e9, 1e7] })
  pronyFits.mockResolvedValue([])
  setPrimary.mockResolvedValue({ ...CURVE, is_primary: true })
})

describe('장비가 만든 마스터커브 가져오기', () => {
  it('장비가 계산해 준 표가 없으면 아예 안 뜬다', async () => {
    // 대부분의 시험에는 없다. 늘 보이면 "이건 뭐지" 가 하나 는다.
    importableCurves.mockResolvedValue([])
    show()
    await waitFor(() => expect(importableCurves).toHaveBeenCalled())
    // **데이터가 화면에 닿은 뒤에 「없다」 를 본다**(2026-11-28 전반 점검) — 호출만 기다리면 응답이
    // 늦는 머신에서 빈 화면을 보고 틀린 이유로 통과한다.
    await act(async () => {
      await importableCurves.mock.results[0]?.value
    })
    expect(screen.queryByLabelText('장비가 만든 마스터커브')).toBeNull()
  })

  it('못 쓰는 표도 이유와 함께 보인다', async () => {
    // 걸러 버리면 "내 파일에 있는 그 표가 왜 안 보이지" 가 된다.
    show()
    const shown = await screen.findByText('TTS - shift factors')
    expect(shown).toBeTruthy()
    expect(block().getByText(/저장 탄성률 열이 없습니다/)).toBeTruthy()
  })

  it('못 쓰는 표는 고를 수 없다', async () => {
    show()
    await screen.findByText('TTS - shift factors')
    expect(block().getByLabelText('TTS - shift factors 선택')).toBeDisabled()
  })

  it('기준 온도를 안 적으면 안 보낸다', async () => {
    // **틀린 온도로 등록하면 그 곡선은 조용히 다른 온도의 해석에 쓰인다.**
    show()
    await screen.findByText(/TTS - master curve/)
    expect(block().getByRole('button', { name: '가져오기' })).toBeDisabled()
    expect(importMasterCurve).not.toHaveBeenCalled()
  })

  it('이름에 적힌 온도를 자동으로 채우지 않는다', async () => {
    // 힌트로만 보인다 — 장비가 다른 뜻으로 적은 숫자가 기준 온도로 굳으면 안 된다.
    show()
    await screen.findByText(/TTS - master curve/)
    expect(block().getByText(/이름에 적힌 온도: 20.0/)).toBeTruthy()
    expect(block().getByLabelText('기준 온도')).toHaveValue('')
  })

  it('적은 온도를 켈빈으로 바꿔 보낸다', async () => {
    // **여기가 조용히 틀리는 자리다.** 20 을 20 K 로 보내면 -253 °C 곡선이 된다.
    show()
    await screen.findByText(/TTS - master curve/)
    await userEvent.type(block().getByLabelText('기준 온도'), '20')
    await userEvent.click(block().getByRole('button', { name: '가져오기' }))
    await waitFor(() => expect(importMasterCurve).toHaveBeenCalled())
    expect(importMasterCurve).toHaveBeenCalledWith('run-1', {
      curve_key: 'tts_master_curve_20_0_c',
      reference_temperature_k: 293.15,
    })
  })

  it('여럿이면 고른 것을 보낸다', async () => {
    const other = { ...MASTER, curve_key: 'tts_master_curve_60_0_c', label: 'TTS - 60 °C' }
    importableCurves.mockResolvedValue([MASTER, other, SHIFTS])
    show()
    await screen.findByText('TTS - 60 °C')
    await userEvent.click(block().getByLabelText('TTS - 60 °C 선택'))
    await userEvent.type(block().getByLabelText('기준 온도'), '60')
    await userEvent.click(block().getByRole('button', { name: '가져오기' }))
    await waitFor(() => expect(importMasterCurve).toHaveBeenCalled())
    expect(importMasterCurve.mock.calls[0][1].curve_key).toBe('tts_master_curve_60_0_c')
  })

  it('가져오고 나면 목록을 다시 읽는다', async () => {
    // 안 그러면 "눌렀는데 아무 일도 안 일어났다" 가 된다 — 등록은 됐는데 화면이 옛것이다.
    show()
    await screen.findByText(/TTS - master curve/)
    await waitFor(() => expect(masterCurves).toHaveBeenCalledTimes(1))
    await userEvent.type(block().getByLabelText('기준 온도'), '20')
    await userEvent.click(block().getByRole('button', { name: '가져오기' }))
    await waitFor(() => expect(masterCurves).toHaveBeenCalledTimes(2))
  })
})

describe('마스터커브 상세', () => {
  it('곡선과 숫자를 함께 보여 준다', async () => {
    // **견주는 것이 이 화면의 일이다.** 세로로 이어 붙이면 곡선이 화면 하나를
    // 먹어서, 이동인자를 볼 때 곡선이 화면 밖으로 나간다.
    masterCurves.mockResolvedValue([CURVE])
    show()
    expect(await screen.findByText('이동인자')).toBeInTheDocument()
    expect(screen.getByText(/Prony 계수 적합/)).toBeInTheDocument()
    // 겹치기에 쓴 모델의 계수도 그대로 남는다.
    expect(screen.getByText(/C1 /)).toBeInTheDocument()
  })

  it('G′ 로 잰 곡선은 겹칠 스윕이 없어도 축이 G′ 다', async () => {
    // 가져온 마스터커브만 있는 시험은 스윕 목록이 422 다 — 그것만 보면 G′ 곡선에 E′ 축 이름이
    // 붙었다(2026-10-20 검토). 곡선이 든 판정을 먼저 본다.
    sweeps.mockRejectedValue(new Error('겹칠 수 있는 온도 스윕이 1개뿐입니다.'))
    masterCurves.mockResolvedValue([{ ...CURVE, modulus_basis: 'G' }])
    show()
    // 축 단위는 표에서(2026-11-28) — 그림만 Pa 였다.
    expect(await screen.findByText(axisLabel('저장 전단 탄성률 G′', 'Pa'))).toBeInTheDocument()
  })
})

describe('대표 마스터커브', () => {
  const OTHER = {
    ...CURVE,
    id: 'curve-2',
    reference_temperature_k: 303.15,
    is_primary: false,
  }

  it('어느 것이 대표인지 표시한다', async () => {
    // **재료로 나가는 것은 대표 하나다.** 전에는 「가장 최근 것」 이 말없이 쓰여,
    // 하나 더 만든 순간 재료 쪽 계산이 바뀌는데 화면에 아무 표시가 없었다.
    masterCurves.mockResolvedValue([CURVE, OTHER])
    show()
    // 「대표」 라는 글자는 안내 문장에도 있다 — **배지**가 목록의 그 곡선에
    // 붙어 있는지를 본다.
    const marks = await screen.findAllByText('대표')
    expect(marks.some((one) => one.closest('button'))).toBe(true)
  })

  it('고른 것이 대표가 아니면 옮길 수 있다', async () => {
    masterCurves.mockResolvedValue([OTHER, CURVE])
    show()
    // 목록의 첫 곡선이 골라진다 — 그것이 대표가 아니면 옮기는 길이 보여야 한다.
    const move = await screen.findByRole('button', { name: '고른 것을 대표로' })
    await userEvent.click(move)
    await waitFor(() => expect(setPrimary).toHaveBeenCalledWith('curve-2'))
    // **옮긴 뒤 다시 읽는다.** 안 읽으면 배지가 옛 자리에 남는다.
    await waitFor(() => expect(masterCurves).toHaveBeenCalledTimes(2))
  })

  it('이미 대표면 옮기는 길을 안 만든다', async () => {
    masterCurves.mockResolvedValue([CURVE, OTHER])
    show()
    await screen.findAllByText('대표')
    expect(screen.queryByRole('button', { name: '고른 것을 대표로' })).toBeNull()
  })
})

const FIT = {
  id: 'fit-1',
  master_curve_id: 'curve-1',
  equilibrium_pa: 1e7,
  instantaneous_pa: 1e9,
  terms: [
    { modulus_pa: 5e8, relaxation_time_s: 0.1 },
    { modulus_pa: 4e8, relaxation_time_s: 10 },
  ],
  normalized_rmse: 0.02,
  bic: -120,
  at_bound: [],
  candidates: [],
  created_at: '2026-08-23T00:00:00Z',
}

describe('지우기와 대표 해제', () => {
  // v1.285.0 보고: 마스터커브 · Prony 를 지우거나 대표에서 내릴 길이 없었다.
  const OTHER = { ...CURVE, id: 'curve-2', reference_temperature_k: 303.15, is_primary: false }

  it('곡선이 하나뿐이어도 대표를 해제할 수 있다', async () => {
    masterCurves.mockResolvedValue([CURVE])
    unsetPrimary.mockResolvedValue({ ...CURVE, is_primary: false })
    show()
    await userEvent.click(await screen.findByRole('button', { name: '대표 해제' }))
    await waitFor(() => expect(unsetPrimary).toHaveBeenCalledWith(CURVE.id))
  })

  it('대표는 지우기를 잠그고, 대표가 아니면 확인 뒤 지운다', async () => {
    masterCurves.mockResolvedValue([CURVE, OTHER])
    removeMasterCurve.mockResolvedValue(undefined)
    show()
    expect(await screen.findByRole('button', { name: '이 마스터커브 지우기' })).toBeDisabled()

    await userEvent.click(screen.getByRole('button', { name: /30/ }))
    await userEvent.click(screen.getByRole('button', { name: '이 마스터커브 지우기' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('Prony 적합을 함께 지웁니다')
    await userEvent.click(within(dialog).getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(removeMasterCurve).toHaveBeenCalledWith('curve-2'))
  })

  it('Prony 적합을 지운다 — 남는 적합이 있으면 그것이 쓰인다고 말한다', async () => {
    masterCurves.mockResolvedValue([CURVE])
    pronyFits.mockResolvedValue([FIT, { ...FIT, id: 'fit-old' }])
    removePronyFit.mockResolvedValue(undefined)
    show()
    await userEvent.click(await screen.findByRole('button', { name: '이 적합 지우기' }))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('그 앞에 맞춘 적합이 쓰입니다')
    await userEvent.click(within(dialog).getByRole('button', { name: '삭제' }))
    await waitFor(() => expect(removePronyFit).toHaveBeenCalledWith(FIT.id))
  })
})

describe('겹칠 곡선 고르기', () => {
  // 2026-11-14(VOC 53): -40 °C 부터 오르는 램프가 중앙값 온도의 스윕으로 하나 더 겹쳐졌다. 램프는
  // 기본으로 빼 두고, 사람이 고르면 넣는다 — 서버에 고른 곡선을 그대로 보낸다.
  const sweep = (key: string, celsius: number, ramp = false) => ({
    curve_key: key,
    label: ramp ? '온도 램프' : `스윕 ${celsius}`,
    temperature_k: celsius + 273.15,
    point_count: 8,
    minimum_frequency_hz: 0.1,
    maximum_frequency_hz: 10,
    temperature_spread_k: ramp ? 100 : 0.3,
    is_ramp: ramp,
  })

  beforeEach(() => {
    sweeps.mockResolvedValue({
      items: [sweep('k1', -40), sweep('k2', -20), sweep('k3', 10, true)],
      warnings: [],
      modulus_basis: 'E',
    })
    createMasterCurve.mockResolvedValue(CURVE)
  })

  it('램프는 기본으로 빼고 고른 곡선만 보낸다', async () => {
    const user = userEvent.setup()
    show()
    const picks = within(await screen.findByLabelText('겹칠 곡선'))
    expect(picks.getByRole('button', { name: /온도 램프 \(램프\)/ })).toHaveAttribute(
      'aria-pressed',
      'false'
    )
    await user.click(screen.getByRole('button', { name: '겹치기' }))
    await waitFor(() => expect(createMasterCurve).toHaveBeenCalledTimes(1))
    expect(createMasterCurve.mock.calls[0][1].curve_keys).toEqual(['k1', 'k2'])
  })

  it('사람이 고르면 램프도 넣는다', async () => {
    const user = userEvent.setup()
    show()
    const picks = within(await screen.findByLabelText('겹칠 곡선'))
    await user.click(picks.getByRole('button', { name: /온도 램프/ }))
    await user.click(screen.getByRole('button', { name: '겹치기' }))
    await waitFor(() => expect(createMasterCurve).toHaveBeenCalledTimes(1))
    expect(createMasterCurve.mock.calls[0][1].curve_keys).toEqual(['k1', 'k2', 'k3'])
  })
})

describe('장비 값 이동인자', () => {
  // 2026-11-15 사용자 결정: 기준 온도를 뺀 모든 온도에 이동인자를 적어야 한다. 전에는 빈 칸이
  // 0(안 민다)으로 나가 그 온도의 스윕이 기준 자리에 그대로 겹쳤고 오류가 없었다.
  const sweep = (key: string, celsius: number) => ({
    curve_key: key,
    label: `스윕 ${celsius}`,
    temperature_k: celsius + 273.15,
    point_count: 8,
    minimum_frequency_hz: 0.1,
    maximum_frequency_hz: 10,
    temperature_spread_k: 0.3,
    is_ramp: false,
  })

  beforeEach(() => {
    // 기준은 가장 높은 온도(20 °C)가 먼저 잡힌다 — -40 · -20 °C 두 칸을 적어야 한다.
    sweeps.mockResolvedValue({
      items: [sweep('k1', -40), sweep('k2', -20), sweep('k3', 20)],
      warnings: [],
      modulus_basis: 'E',
    })
    createMasterCurve.mockResolvedValue(CURVE)
  })

  async function manualMode() {
    const user = userEvent.setup()
    show()
    await screen.findByLabelText('겹칠 곡선')
    await user.click(screen.getByRole('button', { name: '장비 값' }))
    const inputs = screen.getAllByLabelText(/log a_T$/)
    return { user, inputs }
  }

  it('빈 칸이 있으면 보내지 않고 어느 온도인지 짚는다', async () => {
    const { user, inputs } = await manualMode()
    // 차례는 온도 오름차순 — -40 · -20 · 20(기준, 잠김).
    expect(inputs).toHaveLength(3)
    expect(inputs[2]).toBeDisabled()
    await user.type(inputs[0], '3.1')
    await user.click(screen.getByRole('button', { name: '겹치기' }))
    expect(await screen.findByText(/이동인자를 적지 않은 온도가 있습니다/)).toBeInTheDocument()
    const said = screen.getByText(/이동인자를 적지 않은 온도가 있습니다/).textContent ?? ''
    expect(said).toContain('-20')
    expect(said).not.toContain('-40')
    expect(createMasterCurve).not.toHaveBeenCalled()
  })

  it('빈 칸과 숫자가 아닌 칸을 함께 말한다', async () => {
    const { user, inputs } = await manualMode()
    await user.type(inputs[0], '1,5')
    await user.click(screen.getByRole('button', { name: '겹치기' }))
    const said = (await screen.findByText(/이동인자가 숫자가 아닙니다/)).textContent ?? ''
    expect(said).toContain('이동인자를 적지 않은 온도가 있습니다')
    expect(createMasterCurve).not.toHaveBeenCalled()
  })

  it('모두 적으면 적은 값을 그대로 보내고 기준은 0 이다', async () => {
    const { user, inputs } = await manualMode()
    await user.type(inputs[0], '3.1')
    await user.type(inputs[1], '-0.5')
    await user.click(screen.getByRole('button', { name: '겹치기' }))
    await waitFor(() => expect(createMasterCurve).toHaveBeenCalledTimes(1))
    const sent = createMasterCurve.mock.calls[0][1]
    expect(sent.method).toBe('manual')
    expect(sent.manual_shifts).toEqual({
      [String(-40 + 273.15)]: 3.1,
      [String(-20 + 273.15)]: -0.5,
      [String(20 + 273.15)]: 0,
    })
  })
})
