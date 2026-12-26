#include <cmath>
#include <cstdint>
// Four-channel multiplexed signed int16, round voltage to nearest DAC code.
extern "C" __declspec(dllexport) int synth(int16_t* dst,int n,int ch,int shape,
    int cycles,double phase,double duty,double span,double offset,int range,int stride) {
    if(!dst||n<32||ch<0||ch>=stride||stride>4||shape<0||shape>5||cycles<0||cycles>=n/2||range<80||range>2500) return -1;
    for(int i=0;i<n;i++){
        double p=double((int64_t(i)*cycles)%n)/n+phase;
        p-=std::floor(p);
        double v=0;
        switch(shape){
            case 0: v=0.5*std::sin(6.283185307179586*p);break;
            case 1: v=0.5-2*std::abs(p-0.5);break;
            case 2: v=p<duty?0.5:-0.5;break;
            case 3: v=p<duty?1.:0.;break;
            case 4: v=p-0.5;break;
            case 5: break;
        }
        double code=(offset+span*v)*32767/range;
        if(!std::isfinite(code)||std::abs(code)>32767.000001) return -2;
        dst[stride*i+ch]=int16_t(std::lround(code));
    }
    return 0;
}
