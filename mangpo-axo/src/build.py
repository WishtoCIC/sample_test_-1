s=open('template.html').read(); d=open('data/model.json').read().replace('</','<\\/')
open('mangpo-axo.html','w').write(s.replace('/*DATA*/',d))
