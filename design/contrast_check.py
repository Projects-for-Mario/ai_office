# Проверка контраста WCAG AA для токенов дизайн-системы (текст >= 4.5)
def lum(h):
    h = h.lstrip('#')
    c = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
    c = [x / 12.92 if x <= .03928 else ((x + .055) / 1.055) ** 2.4 for x in c]
    return .2126 * c[0] + .7152 * c[1] + .0722 * c[2]


def cr(a, b):
    la, lb = sorted((lum(a), lum(b)), reverse=True)
    return (la + .05) / (lb + .05)


T = {
    'dark': dict(bg='#12141f', surface='#1b1e2e', surface2='#242840', text='#f2f1fb', muted='#a9abc9',
                 accent='#9a8cff', ok='#3ddc97', warn='#f5c451', err='#ff7b7b', info='#6cc0ff',
                 rehab='#6fc1c9', comedy='#ff9a62'),
    'light': dict(bg='#f5f4fb', surface='#ffffff', surface2='#ecebf7', text='#1d1d2b', muted='#575a78',
                  accent='#5333e6', ok='#0a6e45', warn='#8a5700', err='#c22a2a', info='#0b62b8',
                  rehab='#1d6f7a', comedy='#a63f0a'),
}
bad = 0
for th, c in T.items():
    for fg in ('text', 'muted', 'accent', 'ok', 'warn', 'err', 'info', 'rehab', 'comedy'):
        for bg in ('bg', 'surface', 'surface2'):
            r = cr(c[fg], c[bg])
            ok = r >= 4.5
            bad += not ok
            print(f'{th:5} {fg:7} on {bg:8} {r:5.2f} {"OK" if ok else "FAIL"}')
    on = '#12141f' if th == 'dark' else '#ffffff'
    r = cr(on, c['accent'])
    bad += r < 4.5
    print(f'{th:5} текст на кнопке accent {r:5.2f} {"OK" if r >= 4.5 else "FAIL"}')
print('FAILS:', bad)
