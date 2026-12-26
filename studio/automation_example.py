"""Offline by default. python automation_example.py [project.json]"""
import sys
from copy import deepcopy
import aodstudio as aod

def main():
    cfg=aod.load_config(sys.argv[1]) if len(sys.argv)>1 else aod.example_config('survey_reference')
    original=aod.generate(cfg)
    print('Original:',original)
    edit=deepcopy(cfg)
    axis=next(ch for ch in edit['channels'] if ch['enabled'])
    axis['gain']=float(axis['gain'])*.90
    edited=aod.generate(edit)
    print('Edited:',edited)
    print('Same digital output:',original.matches(edited))
    print('First 8 interleaved samples:',edited.samples[:8].tolist())
    if len(sys.argv)==1:
        result=aod.uniformize(cfg,rounds=3)
        print(f'Simulation best round {result.best_round}, RMS {result.rms_fraction:.3%}')
    print('Offline example finished. No device accessed.')

if __name__=='__main__':main()
