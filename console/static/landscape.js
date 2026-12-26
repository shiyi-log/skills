// 用固定种子绘制本地技能库的山水横幅。按设备像素比缩放，不请求远程图片。
export function paint(canvas) {
  const W = 1200, H = 196, ratio = Math.min(devicePixelRatio || 1, 2);
  canvas.width = W * ratio;
  canvas.height = H * ratio;
  const ctx = canvas.getContext('2d');
  ctx.scale(ratio, ratio);
  let seed = 42;
  const rnd = () => ((seed = Math.imul(seed, 1664525) + 1013904223 >>> 0) / 4294967296);
  function gradient(top, bottom, ...colors) {
    const g = ctx.createLinearGradient(0,top,0,bottom);
    colors.forEach((color,i)=>g.addColorStop(i/(colors.length-1),color));
    return g;
  }
  function path(color, d, thickness=0) {
    const p = new Path2D(d);
    if (thickness) {
      ctx.lineWidth = thickness;
      ctx.strokeStyle = color;
      ctx.stroke(p);
    } else {
      ctx.fillStyle = color;
      ctx.fill(p);
    }
  }
  function rect(color,x,y,w,h) {
    ctx.fillStyle=color;ctx.fillRect(x,y,w,h);
  }
  function sun(color,x,y,r) {
    ctx.fillStyle=color;ctx.beginPath();ctx.arc(x,y,r,0,Math.PI*2);ctx.fill();
  }
  function fir(x,y,h,c) {
    const w = h*(.105+rnd()*.1);
    let outline = 'M'+x+' '+(y-h);
    for(const side of [-1,1]) {
      let points=[];
      for(let i=0;i<9;i++){
        const t = i*.086+.12;
        points.push([x+side*w*t*(.8+.6*rnd()), y-h*(1-t)],
                    [x+side*w*t*.45, y-h*(1-t+.024)]);
      }
      points.push([x, y-h*.115]);
      if(side===1)points.reverse();
      for (const [a,b] of points) outline+='L'+a+' '+b;
    }
    rect(c,x-h*.011,y-h*.38,Math.max(1,h*.022),h*.39);
    path(c,outline+'Z');
  }
  function ridge(points, fill, height=0, start=240) {
    // 在控制点间叠加两层细小扰动，保留远山的轮廓。
    let d='M'+points[0][0]+' '+H, j=0;
    for(let x=points[0][0];x<=W;x+=2){
      if(x>points[j+1][0]) j++;
      const [a,b]=points[j], [c,e]=points[j+1];
      const y=b+(e-b)*(x-a)/(c-a)+Math.sin(x/8)*1.2+Math.sin(x/3.7)*.7+rnd()*1.3;
      d+='L'+x+' '+y;
      if(height&&x>start) fir(x, y+2,2+height*(.24+.76*rnd()),fill);
    }
    path(fill,d+'V'+H+'Z');
  }
  rect(gradient(0,H,'#bde2d8','#f4f4d7','#ddedcf'),0,0,W,H);
  const haze=ctx.createRadialGradient(833,63,8,833,63,180);
  haze.addColorStop(0,'#fff7cb');haze.addColorStop(1,'#fff9c600');rect(haze,500,0,700,H);
  sun('#fffcef',824,60,27);
  path('#ffffff99','M466 48q12-7 36-7q18-15 43-7q29 0 32 8l48 5zM871 22q14-5 29-5q25-12 40 1l43 4zM730 68l40-5 31 4 56 2zM351 75q39-11 76-1l46 2zM1020 57q38-11 46-6l41 6Z');
  ridge([[0,144],[306,104],[406,123],[549,81],[600,92],[664,62],[695,68],[722,55],[808,104],[881,68],[918,87],[987,49],[1036,61],[1096,38],[1200,69]],gradient(50,125,'#a4cfc2','#e0edcf'));
  path('#f4f6dc99','M683 73l39-19 30 19-20-8 1 7-12-10-10 11 3-10zM938 75l48-27 49 14-39 0-10-6-9 10-2-6z');
  ridge([[0,166],[377,104],[441,113],[552,93],[606,104],[661,92],[770,126],[822,109],[863,116],[940,80],[1004,94],[1087,51],[1141,68],[1200,40]],gradient(55,140,'#72b4aa','#c7e2c7'));
  ridge([[0,162],[377,116],[444,140],[550,109],[600,119],[667,122],[724,143],[805,132],[877,102],[947,113],[1046,74],[1108,89],[1200,49]],gradient(70,148,'#498f86','#b5d8bc'),7);
  ridge([[0,171],[395,135],[494,110],[560,128],[626,145],[705,157],[846,143],[912,130],[977,113],[1050,104],[1163,74],[1200,80]],gradient(69,159,'#328476','#8ec3a9'),14);
  rect(gradient(150,196,'#d2e5c9','#81c8ba'),0,150,W,50);
  for(let i=0;i<120;i++) rect(rnd()>.5?'#eff3d7ab':'#489c912b',440+rnd()*565,150+rnd()*49,rnd()*45+2,.45+rnd());
  for(let i=0;i<28;i++)rect('#fff6caa0',810+rnd()*26,150+rnd()*32,rnd()*26,.8);
  path('#428c77','M1200 86L1038 124L970 129Q900 135 833 153L856 154L811 158L1200 191Z');
  for(let i=0;i<53;i++){
    const x=850+rnd()*330;
    fir(x,155-(x-840)*.08,8+rnd()*(x-815)*.21,'#418775');
  }
  path('#649f74','M810 158Q917 143 950 134Q1024 129 1200 122V196H988L946 174L963 169Z');
  path('#aaca85','M825 159L945 140L1040 132L1009 149L1103 162L1005 177L959 168Z');
  path('#f3d697','M991 140Q960 157 1039 161T1023 185H999Q1080 169 1019 165Q943 156 987 140Z');
  // 小木屋、瓦面和窗格
  for(const [x,y,h] of [[929,144,51],[950,142,71],[1064,144,88],[1089,143,78],[911,149,43]])fir(x,y,h,'#2c6d5b');
  path('#44785580','M941 146L1039 137L1079 143L976 153Z');
  rect('#835139',954,119,79,24);
  path('#f3bd79','M965 116L989 91L1014 119V143H965Z');
  path('#9c5c34','M968 119L989 99L1010 119V128L990 103L968 124Z');
  path('#703c2c','M985 93L1018 93L1041 122L1007 122Z');
  path('#d66f40','M988 92L1018 92L1039 119H1009Z');
  for(let i=1;i<7;i++)path('#ac5734','M'+(988+i*4.6)+' 93l20 25',1);
  rect('#7c4d36',1010,84,6,19);rect('#572f27',1009,83,8,3);
  path('#ffffff9c','M1013 82Q1019 74 1008 70T1007 57T989 44Q1012 46 1009 57T1014 71Q1023 75 1013 82');
  path('#543b2e','M952 122L987 87L1017 122H1009L987 97L962 122Z');
  path('#f88a4d','M950 119L987 85L1016 119L1013 120L987 91L955 121Z');
  rect('#784c31',983,125,10,18);rect('#ffd98b',985,127,6,7);
  for(const x of [970,998,1018]){
    rect('#52382b',x,124,9,11);rect('#ffdc86',x+1,125,7,8);
    rect('#614832',x+4,125,1,8);rect('#674134',x+1,129,7,1);
  }
  sun('#53372b',987,109,4);sun('#ffe28c',987,109,2.5);
  rect('#543b2e',962,142,73,2);
  path('#194f48','M897 147L950 146 980 149 927 151Z');
  for(const [x,y,h] of [[884,155,34],[915,150,29],[942,149,47],[1049,157,64],[1070,160,74],[1094,159,108],[1129,163,126],[1178,143,112]])fir(x,y,h,'#225f52');
  for(let i=0;i<85;i++){
    const x=870+rnd()*276;
    const y=154+(x-870)*.038+rnd()*7;
    if(x<972||x>1068)sun(['#628f57','#d3ca66','#efad56','#75a761'][i%4],x,y,1.1+rnd()*3);
  }
  path('#276957','M919 196Q1098 165 1200 110V196Z');
  path('#154f49','M992 196L1200 129V196Z');
  for(let i=0;i<45;i++){
    const x=1032+rnd()*175;
    fir(x,197-(x-1015)*.19,10+rnd()*(x-1000)*.45,'#215b4e');
  }
  for(const [x,h] of [[1086,70],[1113,90],[1140,125],[1161,153],[1195,193],[1058,42],[1029,30]])fir(x,207,h,'#124840');
  path('#74aa82','M0 196L0 117Q351 124 494 140L610 158L538 159L631 168L692 173L564 175L657 187L711 196Z');
  for(let i=0;i<80;i++){const x=374+rnd()*225;fir(x,164+(x-470)*.09,6+(600-x)*.25*rnd(),'#659d78')}
  path('#49886b','M206 196V114L429 150L572 173L628 192Z');
  for(const [x,h] of [[438,88],[467,111],[526,65],[545,43],[570,29],[586,24],[420,70],[610,15]])fir(x,183,h,'#3d7f61');
  path('#286957','M144 196V136Q316 131 541 179L639 196Z');
  for (const [x,y,s] of [[656,37,1],[675,28,.7],[695,42,.81],[876,48,.78],[891,39,.48]]){
    ctx.save();ctx.translate(x,y);ctx.scale(s,s);
    path('#31635b','M-7 -3 Q-2 -3 0 1 Q2 -3 7 -4 Q3 -1 0 4Z');ctx.restore();
  }
  const veil = ctx.createLinearGradient(175,0,730,35);
  veil.addColorStop(0,'#e5f5ee');veil.addColorStop(.32,'#e5f5eef0');veil.addColorStop(.65,'#e4f6ec98');veil.addColorStop(1,'#ecf6e700');
  rect(veil,0,0,W,H);
}
