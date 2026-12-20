import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { MotionConfig } from "motion/react";
import data from "./data.json";
import { Hero, Marquee, Nav } from "./components/Top";
import Results from "./components/Results";
import Live from "./components/Live";
import { Contact, Faq, Footer, How, Risk, Strategies, Views } from "./components/Sections";
import "./styles.css";

function App() {
  return (
    // reducedMotion="user": people who turn animations off on their phone/PC get a still page
    <MotionConfig reducedMotion="user">
      <Nav />
      <main>
        <Hero data={data} />
        <Marquee />
        <Live />
        <Results data={data} />
        <Strategies data={data} />
        <How />
        <Risk />
        <Views />
        <Faq data={data} />
        <Contact />
      </main>
      <Footer />
    </MotionConfig>
  );
}

createRoot(document.getElementById("root")).render(<StrictMode><App /></StrictMode>);
