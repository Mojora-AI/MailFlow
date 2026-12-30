/** Original restrained procedural line pattern for the mock edition. */
export function MojoraDataWave(): JSX.Element {
  const bands = Array.from({length: 6}, (_, i) => `M 0 ${70+i*11} Q 280 ${30+i*14} 530 ${100+i*9} T 1080 ${80+i*11} T 1600 ${70+i*12}`)
  return <div className="dash-wave" aria-hidden="true"><svg className="mojora-data-wave" viewBox="0 0 1600 240" preserveAspectRatio="none" fill="none">{bands.map((d,i)=><path key={i} d={d} stroke="#d8c6a1" strokeWidth="1.5" opacity={0.10+i*0.04}/>)}</svg></div>
}
