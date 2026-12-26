from array_wave import *
import tempfile, sys

def preset(name):
    return [(a['count'],a['center'],a['spacing'],100,80) for a in PRESETS[name]]

def check(out):
    for name in PRESETS:
        p,info=build(name,'1.024 ms',preset(name))
        folder=out/name
        export(p,info,folder)
        a=(folder/'AODSample1.bin').read_bytes()
        b=(folder/'AWG2.bin').read_bytes()
        assert len(a)==2097152 and len(b)==2097152
        assert b==a
        assert any(a)
        for i,axis in enumerate(info['axes']):
            assert 0 < axis['peak_codes'] <= 4097
            for j in range(0,524288,139):
                expected=sum(amp*math.sin(math.tau*hz*j/FS+ph) for hz,amp,ph in axis['tones'])
                assert abs(p[0][2*j+i]-expected)<.50001
        print(name,'PASS',hashlib.sha256(a).hexdigest())
    p,info=build(CUSTOM,'10.24 ms',[(47,100,748123.456,100,80),(1,101.625,1,100,80)])
    assert info['grid_Hz']==97.65625 and len(set(p[3][0]))==47
    for bad in (0,1,40000000):
        try:build(CUSTOM,'1.024 ms',[(25,88,bad,100,80),(1,101.625,1,100,80)])
        except ValueError:continue
        raise AssertionError('invalid frequency accepted')
    print('custom PASS')

if __name__=='__main__':
    if len(sys.argv)>1:check(Path(sys.argv[1]))
    else:
        with tempfile.TemporaryDirectory() as t:check(Path(t))

