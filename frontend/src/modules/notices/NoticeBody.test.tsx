/**
 * 공지 본문 — **한 줄 안의 `**굵게**` · `` `코드` `` 만 그린다**(2026-11-28).
 *
 *   한 줄 안의 짝은 그린다
 *   줄을 넘는 짝은 글자 그대로 — 앞에 바른 짝이 섞여도 같다. 전에는 split 의 사이 글이
 *   `**` 로 시작하고 끝나면 통째로 굵게 그렸다(SimEngBay · CompCore 에서 같은 결함을 고쳤다)
 *   HTML · 짝 없는 역따옴표 · `****` 는 글자 그대로
 */

import { render } from '@testing-library/react'
import { describe, expect, it } from 'vitest'

import { NoticeBody } from '@/modules/notices/NoticeBody'

function draw(text: string) {
  const { container } = render(<NoticeBody text={text} />)
  return container.firstElementChild as HTMLElement
}

describe('NoticeBody', () => {
  it('한 줄 안의 굵게 · 코드는 그린다', () => {
    const body = draw('앞 **굵게** 가운데 `코드` 뒤')
    expect(body.querySelector('strong')?.textContent).toBe('굵게')
    expect(body.querySelector('code')?.textContent).toBe('코드')
    expect(body.textContent).toBe('앞 굵게 가운데 코드 뒤')
  })

  it('줄을 넘는 짝은 글자 그대로 둔다', () => {
    const body = draw('**한 줄\n다음 줄**')
    expect(body.querySelector('strong')).toBeNull()
    expect(body.textContent).toBe('**한 줄\n다음 줄**')

    const code = draw('`한 줄\n다음 줄`')
    expect(code.querySelector('code')).toBeNull()
    expect(code.textContent).toBe('`한 줄\n다음 줄`')
  })

  it('앞에 바른 짝이 섞여도 줄을 넘는 짝은 그리지 않는다', () => {
    // 바른 짝 바로 뒤에 붙으면 사이 글이 `**` · 역따옴표로 시작하고 끝난다 — 고치기 전에 그려지던 꼴
    const bold = draw('`코드`**줄을\n넘는**')
    expect(bold.querySelector('code')?.textContent).toBe('코드')
    expect(bold.querySelector('strong')).toBeNull()
    expect(bold.textContent).toBe('코드**줄을\n넘는**')

    const code = draw('**굵게**`줄을\n넘는`')
    expect(code.querySelector('strong')?.textContent).toBe('굵게')
    expect(code.querySelector('code')).toBeNull()
    expect(code.textContent).toBe('굵게`줄을\n넘는`')
  })

  it('HTML · 짝 없는 역따옴표 · **** 는 글자 그대로 나온다', () => {
    const body = draw('<b>굵게</b> `짝 없음 ****')
    expect(body.querySelector('b')).toBeNull()
    expect(body.querySelector('strong')).toBeNull()
    expect(body.querySelector('code')).toBeNull()
    expect(body.textContent).toBe('<b>굵게</b> `짝 없음 ****')
  })
})
