"""Evaluate factor expressions using trailing windows and contemporaneous ranks."""
import ast

import numpy as np

def factor(expression, fields):
    unary={"rank":lambda x:x.rank(axis=1,pct=True),"demean":lambda x:x.sub(x.mean(axis=1),axis=0),
           "neg":lambda x:-x,"abs":abs,"sign":np.sign,"log":np.log}
    binary={"add":lambda x,y:x+y,"sub":lambda x,y:x-y,"mul":lambda x,y:x*y,
            "div":lambda x,y:x/y.replace(0,np.nan),"min2":np.minimum,"max2":np.maximum}
    rolling={"mean":"mean","std":"std","low":"min","high":"max","median":"median","sum":"sum"}
    def evaluate(node):
        if isinstance(node,ast.Name) and node.id in fields: return fields[node.id]
        if not isinstance(node,ast.Call) or not isinstance(node.func,ast.Name) or node.keywords:
            raise ValueError("Expected a registered factor call or market field")
        name,args=node.func.id,node.args
        if name in unary and len(args)==1: return unary[name](evaluate(args[0]))
        if name in binary and len(args)==2: return binary[name](*(evaluate(a) for a in args))
        if len(args)==2 and isinstance(args[1],ast.Constant) and type(args[1].value) is int and 1<=args[1].value<=252:
            x,n=evaluate(args[0]),args[1].value
            if name=="lag": return x.shift(n)
            if name=="delta": return x.diff(n)
            if name=="ret": return x.pct_change(n,fill_method=None)
            if name in rolling: return getattr(x.rolling(n),rolling[name])()
        raise ValueError("Invalid factor operator, arity or trailing window")
    return evaluate(ast.parse(expression,mode="eval").body).replace([np.inf,-np.inf],np.nan)
