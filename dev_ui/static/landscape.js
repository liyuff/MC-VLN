// Low resolution landscape for the masthead. All drawing is on an integer grid.
(() => {
 const canvas = document.getElementById('banner');
 function paint(){
   if (!canvas.clientWidth) return;
   const w=canvas.width=Math.ceil(canvas.clientWidth/3), h=canvas.height=94;
   const g=canvas.getContext('2d');
   let seed=27183;
   function rand(n){seed=(seed*16807)%2147483647; return seed%n}
   function block(x,y,a,b,col){g.fillStyle=col;g.fillRect(Math.floor(x),Math.floor(y),a,b)}
   const sky=g.createLinearGradient(0,0,0,72);
   sky.addColorStop(0,'#cfe6ff');sky.addColorStop(.68,'#edf6ff');sky.addColorStop(1,'#f5f7fc');
   block(0,0,w,h,sky);
   const X=Math.round(w*.765);
   function cloud(x,y,s){
     const c='#ffffff';
     block(x,y,13*s,s,c);block(x+2*s,y-s,9*s,s,c);block(x+5*s,y-s*2,4*s,s,c);
     block(x+s,y+s,9*s,1,'#e2f1ff');block(x+15*s,y,2*s,s,c);
   }
   g.globalAlpha=.8;
   cloud(X-87,12,2);cloud(X+32,6,1);cloud(X+58,18,2);cloud(X-42,23,1);
   cloud(X-151,23,1);cloud(10,8,1);cloud(X-114,7,1);
   g.globalAlpha=1;
   // Distant staggered hills.
   for(let k=0;k<3;k++){
     let value=0;
     const hue=['#b8d4f5','#93bee6','#79bacc'][k];
     for(let i=0;i<w+6;i+=3){
       if(rand(2)) value=rand(4);
       const b=Math.round(32+6*k+7*Math.sin((i-X)/(16-2*k)+k*2)+3*Math.cos(i/5)+value);
       block(i,b,3,68,hue);
       if(k===0) block(i,b,3,rand(4)+1,'#d0e6fc');
     }
   }
   function pine(x,y,n,far=false){
     const a=far?'#6eafb5':'#438c80',b=far?'#87c8c4':'#62b18a',c=far?'#9fd2c9':'#96cf94';
     block(x-1,y-5,2,6,far?a:'#785853');
     for(let j=0;j<3;j++){
       let r=n-j,top=y-3-j*3;
       block(x-r,top-3,r*2+1,4,a);
       block(x-r,top-3,r+1,3,b);
       block(x-r+1,top-4,r*2-1,2,b);
       block(x-r+1,top-4,r,1,c);
     }
     block(x-1,y-15,3,4,b);block(x,y-16,1,2,c);
   }
   for(let i=0;i<w;i+=3+rand(5))pine(i,46+rand(7),3+rand(2),true);
   function grass(x,y,a){
     block(x,y,a,45,'#709976');block(x,y,a,5,'#76b875');block(x,y,a,2,'#a7d875');
     for(let i=0;i<a;i+=2){let t=rand(4);block(x+i,y+2,2,t,'#8dc965');if(rand(3)===1)block(x+i,y-1,1,1,'#98ce75')}
   }
   for(let i=0;i<w;i+=7)grass(i,Math.floor(47+Math.sin(i/12)*3)+rand(3),7);
   for(let i=0;i<6;i++)grass(X-58+i*8,49-2*i,10);
   grass(X-11,38,37);
   for(let i=0;i<7;i++)grass(X+25+8*i,39+i*2,8);
   for(let [a,b,n] of [[-33,42,3],[-22,40,4],[-15,39,3],[24,39,3],[33,40,4],[44,44,3],[65,47,5],[77,48,4]])pine(X+a,b,n);
   function tree(x,y,s){
     block(x-2,y-s,4,s,'#886249');block(x-2,y-s,2,s,'#b28155');
     for(let [dx,dy,r] of [[0,-s-1,6],[4,-s-2,4],[-4,-s-2,4],[0,-s-6,5]]){
       block(x+dx-r,y+dy-r,2*r,r*2,'#448f64');block(x+dx-r,y+dy-r,2*r-2,r*2-2,'#62ab61');
       block(x+dx-r,y+dy-r,r*2-1,2,'#92d36a');
       for(let j=0;j<7;j++)block(x+dx-r+rand(r*2-2),y+dy-r+rand(r*2-2),2,2,['#73bf5d','#519d62','#84c860'][rand(3)]);
     }
   }
   tree(X+17,38,8);tree(X+52,46,9);tree(X-49,48,8);
   // A little tiled windmill with four linen sails.
   const B=(x,y,a,b,c)=>block(X+x,y,a,b,c);
   const wood='#935c48',dark='#644956',red='#cd6044',orange='#f58b46',cream='#fff1cb';
   for(let i=0;i<5;i++){
     const r=6+Math.floor(i/2);
     B(-r,16+i*4,2*r+1,6,wood);B(1-r,16+i*4,2*r-1,5,cream);B(r-3,16+i*4,3,5,'#ebc294');
   }
   B(-8,36,17,2,wood);B(-2,31,5,7,dark);B(-1,32,3,6,wood);B(1,34,1,1,'#f9bf59');
   B(-8,27,17,1,wood);B(-4,21,2,4,'#62839a');B(3,21,2,4,'#62839a');
   for(let i=0;i<8;i++){
     B(-i-1,10+i,i*2+3,2,red);B(-i-1,10+i,i+1,1,orange);
   }
   B(-10,18,21,1,dark);
   for(let i=0;i<4;i++){
     g.save();g.translate(X,19);g.rotate(i*Math.PI/2);
     for(let j=0;j<14;j++)block(j,-j,2,2,wood);
     for(let j=5;j<15;j++){
       block(j+1,1-j,4,2,'#c49673');block(j+1,-j,3,2,'#fffdf0');
       if(j%4===0)block(j+1,-j,2,1,'#f2c883');
     }
     g.restore();
   }
   B(-2,17,5,5,dark);B(-1,18,3,3,'#ffc970');
   for(let i=0;i<26;i++){let a=rand(70)-36; if(Math.abs(a)>9){B(a,36+Math.floor(Math.max(0,Math.abs(a)-16)/4),1,2,'#6aaf58');B(a,36+Math.floor(Math.max(0,Math.abs(a)-16)/4),1,1,['#fff4ae','#f88054','#fdfaf0'][rand(3)])}}
 }
 new ResizeObserver(paint).observe(canvas);
})();

const biomes=['plains','desert','snowy','taiga'];
export function tiles(k){
   const i=biomes.indexOf(k);
   const [sky,ground,sun,rock]=[['#b5e3ff','#73bc50','#afe381','#926345'],['#ffdaa3','#e4a85d','#ffda82','#bb7344'],['#badbff','#95b8e0','#f6fbff','#7996bc'],['#bfe7eb','#559373','#86c18b','#38675c']][i];
   const tree=(x,y,c)=>`<path fill="#7b5240" d="M${x-1} ${y-7}h3v7h-3z"/><path fill="${c}" d="M${x-6} ${y-9}h3v-6h8v3h3v9H${x-6}z"/><path fill="${sun}" opacity=".65" d="M${x-5} ${y-9}h3v-5h4v3h-2v5h-5z"/>`;
   const fir=(x,y,c)=>`<path fill="${rock}" d="M${x-1} ${y-7}h2v7h-2z"/><path fill="${c}" d="M${x} ${y-20}h2v4h2v4h2v3h-2v1h3v5h-13v-5h3v-1h-2v-3h2v-4h3z"/><path fill="${sun}" opacity=".7" d="M${x} ${y-19}h2v4h-2v4h-4v-2h2v-3h2z"/>`;
   return `<svg aria-hidden="true" viewBox="0 0 64 34" shape-rendering="crispEdges" preserveAspectRatio="xMidYMid slice"><path fill="${sky}" d="M0 0h64v34H0z"/><path fill="white" opacity=".85" d="M3 9h4V6h7v2h5v3H3zM47 5h5V3h6v4H47z"/><path fill="${ground}" d="M0 18h14v3h11v2h18v-5h12v-3h9v19H0z"/><path fill="${sun}" d="M0 18h14v3h11v2h18v-5h12v-3h9v3H55v4H44v4H23v-2H13v-3H0zM0 28h21v-2h27v-2h16v10H0z"/><path fill="${ground}" d="M0 30h12v2H0zM31 28h15v2H31zM48 31h16v3H48z"/>
    ${[tree(19,26,'#4d9c47')+tree(41,22,'#469754')+'<path fill="#f26550" d="M9 27h2v2H9zM38 31h2v2h-2z"/>',
       '<path fill="#759649" d="M19 27V10h4v9h3v-6h3v9h-6v5zM48 29V18h3v11z"/><path fill="#d08a48" d="M32 20v-6h4V9h7v5h3v6z"/>',
       '<path fill="#eaf6ff" d="M9 22v-5h6v-5h5V6h8v6h5v6h6v5z"/>'+fir(44,25,'#578da3')+fir(55,29,'#447791'),
       fir(12,24,'#356b58')+fir(30,29,'#254e4a')+fir(45,21,'#49866b')+fir(55,27,'#285c4e')][i]}</svg>`;
 }
